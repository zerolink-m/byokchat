"""Durable map/reduce analysis. Only the current lease may checkpoint or publish."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm.attributes import flag_modified

from byokchat.analysis import engine
from byokchat.analysis.models import AnalysisPart, AnalysisRun
from byokchat.conversations.models import Conversation
from byokchat.db.base import unix_now
from byokchat.generation.context import TokenBudget, tokenizer_for
from byokchat.generation.settings import BUILTIN_FALLBACK_LIMITS
from byokchat.messages.models import Message
from byokchat.providers import client
from byokchat.providers.catalog import effective_settings
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings
from byokchat.users.models import User


async def _target(db, settings):
    if not (settings and settings.analysis_enabled and settings.analysis_provider_id
            and settings.analysis_model and settings.analysis_schema_version == 2):
        return None, None
    provider = await db.scalar(select(Provider).join(User).where(
        Provider.id == settings.analysis_provider_id, User.role == "admin",
    ).with_for_update(read=True))
    model = settings.analysis_model
    stored = provider.models.get(model) if provider else None
    if not isinstance(stored, dict) or not stored.get("available", True):
        return None, None
    limits = effective_settings(stored, provider.response_type, BUILTIN_FALLBACK_LIMITS | settings.fallback_limits)
    reserve = settings.analysis_output_tokens
    maximum = min(limits["max_input_tokens"], limits["context_window"] - reserve)
    if maximum <= 0 or not 0 < reserve <= limits["max_output_tokens"]:
        return None, None
    return provider, dict(
        config_version=settings.analysis_config_version, provider_id=provider.id, model=model,
        prompt_version=settings.analysis_prompt_version, schema_version=settings.analysis_schema_version,
        budget=dict(algorithm=1, maximum=maximum, context_window=limits["context_window"],
                    max_input_tokens=limits["max_input_tokens"], max_output_tokens=limits["max_output_tokens"],
                    output_tokens=reserve, output_limit_parameter=limits.get("output_limit_parameter"),
                    tokenizer=limits.get("tokenizer"), response_type=provider.response_type,
                    real_nsfw_rules=dict(settings.real_nsfw_rules)),
    )


def _due(version):
    now = unix_now()
    c = Conversation
    return or_(
        and_(c.analysis_status == "pending", or_(c.analysis_next_attempt_at.is_(None),
                                                 c.analysis_next_attempt_at <= now)),
        and_(c.analysis_status == "failed", c.analysis_next_attempt_at <= now),
        and_(c.analysis_status == "processing", c.analysis_lease_until <= now),
        and_(c.analysis_status == "completed", or_(
            c.analysis_analyzed_revision.is_(None), c.analysis_config_version.is_(None),
            c.analysis_analyzed_revision != c.analysis_source_revision, c.analysis_config_version != version,
        )),
    )


@dataclass(frozen=True)
class _Job:
    conversation_id: int
    run_id: int
    token: bytes
    target: dict
    lease_seconds: int


def _finish(run, state):
    run.state, run.lease_token, run.finished_at = state, None, unix_now()


@asynccontextmanager
async def _transaction(factory):
    async with factory.begin() as db:
        if db.get_bind().dialect.name == "sqlite":  # No SELECT FOR UPDATE on SQLite.
            await db.execute(text("BEGIN IMMEDIATE"))
        yield db


async def _claim(factory, cid, target, snapshot):
    async with _transaction(factory) as db:
        chat = await db.scalar(select(Conversation).where(
            Conversation.id == cid, _due(target["config_version"]),
        ).with_for_update(skip_locked=True))
        if not chat:
            return
        settings = await db.get(ServiceSettings, 1, with_for_update={"read": True})
        if (await _target(db, settings))[1] != target:
            return
        run = await db.scalar(select(AnalysisRun).where(
            AnalysisRun.conversation_id == cid, AnalysisRun.active_slot == 1,
        ).with_for_update())
        identity = dict(target, source_revision=chat.analysis_source_revision, budget=snapshot)
        if run and any(getattr(run, k) != v for k, v in identity.items()):
            _finish(run, "stale")
            await db.flush()  # Release the unique active slot before INSERT.
            chat.analysis_attempts = 0
            run = None
        flag_modified(chat, "updated_at")  # Suppress the timestamp mixin's onupdate.
        if not run:
            run = AnalysisRun(conversation_id=cid, **identity)
            db.add(run)
        if chat.analysis_attempts >= settings.analysis_max_attempts:
            _finish(run, "failed")
            run.error_code = chat.analysis_error = chat.analysis_error or "ANALYSIS_LEASE_EXPIRED"
            chat.analysis_status, chat.analysis_lease_until, chat.analysis_next_attempt_at = "failed", None, None
            return
        run.state, run.lease_token, run.error_code = "running", uuid.uuid4().bytes, None
        chat.analysis_status, chat.analysis_error, chat.analysis_next_attempt_at = "processing", None, None
        chat.analysis_attempts += 1
        chat.analysis_lease_until = unix_now() + settings.analysis_lease_seconds
        await db.flush()
        return _Job(cid, run.id, run.lease_token, target, settings.analysis_lease_seconds)


@asynccontextmanager
async def _owned(factory, job):
    """Lock in claim order; never update a superseding job, even on failure."""
    async with _transaction(factory) as db:
        chat = await db.get(Conversation, job.conversation_id, with_for_update=True)
        run = await db.get(AnalysisRun, job.run_id, with_for_update=True)
        if not chat or not run or run.state != "running" or run.lease_token != job.token:
            yield None
            return
        if chat.analysis_status != "processing":
            _finish(run, "stale")
            yield None
            return
        settings = await db.get(ServiceSettings, 1, with_for_update={"read": True})
        provider, target = await _target(db, settings)
        now = unix_now()
        if (chat.analysis_lease_until or 0) <= now:
            yield None
            return
        flag_modified(chat, "updated_at")
        if target != job.target or chat.analysis_source_revision != run.source_revision:
            _finish(run, "stale" if target else "cancelled")
            chat.analysis_status, chat.analysis_attempts, chat.analysis_lease_until = "pending", 0, None
            yield None
            return
        yield db, chat, run, settings, provider
        if chat.analysis_status == "processing":
            chat.analysis_lease_until = now + settings.analysis_lease_seconds
        flag_modified(chat, "updated_at")


async def _fail(factory, job, code, part_id=None):
    async with _owned(factory, job) as owned:
        if not owned:
            return
        db, chat, run, settings, _ = owned
        if part_id:
            part = await db.get(AnalysisPart, part_id)
            part.state, part.error_code = "failed", code
        chat.analysis_status, chat.analysis_lease_until = "failed", None
        chat.analysis_error = run.error_code = code
        if chat.analysis_attempts < settings.analysis_max_attempts:
            run.state, run.lease_token = "retry_wait", None
            chat.analysis_next_attempt_at = unix_now() + settings.analysis_interval_seconds
        else:
            _finish(run, "failed")


async def _entries(db, conversation_id):
    rows = await db.execute(select(Message.id, Message.role, Message.content, Message.position.label("position"))
                            .where(Message.conversation_id == conversation_id, Message.is_current.is_(True),
                                   Message.kind.in_(("text", "greeting")))
                            .order_by(Message.position, Message.id))
    return [dict(row) for row in rows.mappings()]


async def _process(factory, job, budget, timeout):
    async with factory() as db:
        entries = await _entries(db, job.conversation_id)
    parts = await asyncio.to_thread(list, engine.build_parts(entries, budget))
    async with _owned(factory, job) as owned:
        if not owned:
            return
        db, chat, run, _, _ = owned
        if not parts:
            _finish(run, "cancelled")
            chat.analysis_status, chat.analysis_attempts, chat.analysis_lease_until = "paused", 0, None
            return
        run.last_message_id = entries[-1]["id"]
        run.parts_count, run.source_tokens = len(parts), parts[-1].end
    results = []
    offset = 0
    for number, part in enumerate(parts, 1):
        if part.start != offset or part.end <= offset or budget.total(part.messages) > budget.maximum:
            raise ValueError("Invalid analysis range or budget")
        weight, offset = part.end - part.start, part.end
        async with _owned(factory, job) as owned:
            if not owned:
                return
            db, _, run, _, provider = owned
            row = await db.scalar(select(AnalysisPart).where(
                AnalysisPart.run_id == job.run_id, AnalysisPart.level == 0, AnalysisPart.part_number == number,
            ))
            if not row:
                row = AnalysisPart(run_id=job.run_id, level=0, part_number=number,
                                   source_token_start=part.start, source_token_end=part.end, attempts=0)
                db.add(row)
            elif (row.source_token_start, row.source_token_end) != (part.start, part.end):
                raise ValueError("Analysis checkpoint mismatch")
            elif row.state == "completed":
                results.append((weight, row.result))
                continue
            row.state, row.error_code = "processing", None
            row.attempts += 1
            await db.flush()
            part_id = row.id
            options = {"max_output_tokens": run.budget["output_tokens"],
                       "output_limit_parameter": run.budget["output_limit_parameter"]}
            db.expunge(provider)
        try:
            answer = await client.generate(provider, job.target["model"], part.messages, options,
                                           allow_private=True, timeout=timeout)
            parsed = engine.parse_result(answer)
        except client.ProviderError as exc:
            code = exc.code if exc.code in client.PROVIDER_CONNECTION_CODES else "PROVIDER_REQUEST_FAILED"
            return await _fail(factory, job, code, part_id)
        except ValueError:
            return await _fail(factory, job, "PROVIDER_INVALID_RESPONSE", part_id)
        async with _owned(factory, job) as owned:
            if not owned:
                return
            row = await owned[0].get(AnalysisPart, part_id)
            row.state, row.result = "completed", parsed
        results.append((weight, parsed))
    result = await asyncio.to_thread(engine.combine, results)
    async with _owned(factory, job) as owned:
        if not owned:
            return
        db, chat, run, settings, _ = owned
        if (result["analyzed_tokens"], result["parts_count"]) != (run.source_tokens, run.parts_count):
            raise ValueError("Incomplete analysis")
        chat.real_nsfw = engine.is_nsfw(result, settings.real_nsfw_rules)
        chat.analysis_result = result
        chat.analysis_run_id = run.id
        chat.analysis_analyzed_revision, chat.analysis_config_version = run.source_revision, run.config_version
        chat.analysis_last_message_id, chat.analysis_completed_at = run.last_message_id, unix_now()
        chat.analysis_status, chat.analysis_attempts, chat.analysis_lease_until = "completed", 0, None
        _finish(run, "completed")
        if settings.analysis_explanations_enabled:
            # Queue immediately; the independent sweep also picks up earlier publications.
            from byokchat.analysis.explanation_state import queue_explanation

            try:
                await queue_explanation(db, chat, settings)
            except ValueError:
                # An incompatible explanation budget must not roll back numeric scores.
                pass


async def _run(factory, job, budget, timeout):
    task = asyncio.create_task(_process(factory, job, budget, timeout))
    try:
        while not (await asyncio.wait([task], timeout=job.lease_seconds / 3))[0]:
            async with _owned(factory, job) as owned:
                if not owned:
                    return
        await task
    except ValueError:
        await _fail(factory, job, "ANALYSIS_INVALID_INPUT")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def process_queue(session_factory, *, timeout=60):
    """Process at most one batch, returning the suggested polling interval in seconds."""
    async with session_factory() as db:
        settings = await db.get(ServiceSettings, 1)
        interval = settings.analysis_interval_seconds if settings else 60
        _, target = await _target(db, settings)
        if not target:
            return interval
        ids = list(await db.scalars(select(Conversation.id).where(_due(target["config_version"]))
                                    .order_by(Conversation.id).limit(settings.analysis_batch_size)))
    if not ids:
        return interval
    limits = target["budget"]
    try:
        tokenizer = await asyncio.to_thread(tokenizer_for, target["model"], limits["tokenizer"])
    except ValueError:
        tokenizer = None
    budget = TokenBudget(limits["maximum"], tokenizer)
    snapshot = dict(limits, tokenizer=tokenizer.name if tokenizer else None, estimated=tokenizer is None)
    for cid in ids:
        job = await _claim(session_factory, cid, target, snapshot)
        if job:
            await _run(session_factory, job, budget, timeout)
    return interval

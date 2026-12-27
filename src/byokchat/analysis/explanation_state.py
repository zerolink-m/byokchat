"""Durable explanation jobs, fenced by the published numeric run and a per-claim token."""

import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import and_, or_, select

from byokchat.analysis import worker
from byokchat.analysis.models import AnalysisExplanation, AnalysisRun
from byokchat.analysis.state import invalidate_explanation_config as invalidate_explanation_config
from byokchat.conversations.models import Conversation
from byokchat.db.base import unix_now
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings


SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Job:
    conversation_id: int
    run_id: int
    token: bytes
    lease_seconds: int
    checkpoint: dict | None
    scores: dict
    target: dict
    provider: Provider
    settings: ServiceSettings


async def target(db, settings):
    if not settings or not settings.analysis_explanations_enabled:
        return None, None
    provider, config = await worker._target(db, settings)
    if not config:
        return None, None
    budget = config["budget"]
    reserve = settings.analysis_explanation_output_tokens
    maximum = min(budget["max_input_tokens"], budget["context_window"] - reserve)
    if maximum <= 0 or not 0 < reserve <= budget["max_output_tokens"]:
        return None, None
    budget.update(maximum=maximum, output_tokens=reserve)
    config["explanation_config_version"] = settings.explanation_config_version
    return provider, config


def due(settings):
    """Find missing/outdated explanations and due retries for current analyses only."""
    c, e = Conversation, AnalysisExplanation
    now = unix_now()
    return and_(
        settings.analysis_enabled, settings.analysis_explanations_enabled,
        c.analysis_status == "completed", c.analysis_run_id.is_not(None), c.analysis_result.is_not(None),
        c.analysis_analyzed_revision == c.analysis_source_revision,
        c.analysis_config_version == settings.analysis_config_version,
        or_(e.id.is_(None), e.status == "stale", e.run_id != c.analysis_run_id,
            e.source_revision != c.analysis_source_revision, e.config_version != c.analysis_config_version,
            e.schema_version != SCHEMA_VERSION, e.explanation_config_version != settings.explanation_config_version,
            and_(e.status == "pending", or_(e.next_attempt_at.is_(None), e.next_attempt_at <= now)),
            and_(e.status.in_(("partial", "failed")), e.next_attempt_at <= now),
            and_(e.status == "processing", e.lease_until <= now)),
    )


def _current(chat, settings):
    return (chat.analysis_status == "completed" and chat.analysis_run_id is not None
            and chat.analysis_result is not None and chat.analysis_analyzed_revision == chat.analysis_source_revision
            and chat.analysis_config_version == settings.analysis_config_version)


def _identity(chat, settings):
    return dict(run_id=chat.analysis_run_id, source_revision=chat.analysis_source_revision,
                config_version=chat.analysis_config_version, schema_version=SCHEMA_VERSION,
                explanation_config_version=settings.explanation_config_version)


async def _locked(db, cid):
    return await db.scalar(select(AnalysisExplanation).where(
        AnalysisExplanation.conversation_id == cid,
    ).with_for_update())


async def _enqueue(db, chat, settings, force):
    row = await _locked(db, chat.id)
    identity = _identity(chat, settings)
    if row is None:
        row = AnalysisExplanation(conversation_id=chat.id)
        db.add(row)
    elif row.status != "stale" and all(getattr(row, k) == v for k, v in identity.items()):
        if not force:
            return row
        if row.status in ("pending", "processing") or row.next_attempt_at is not None:
            raise RuntimeError("Explanation already queued")
    for key, value in identity.items():
        setattr(row, key, value)
    row.status, row.attempts = "pending", 0
    row.checkpoint = row.result = row.error_code = row.completed_at = None
    row.lease_until = row.lease_token = row.next_attempt_at = None
    return row


async def queue_explanation(session, conversation, settings, *, force=False):
    """The caller holds the conversation lock and supplies current settings."""
    if not settings or not _current(conversation, settings) or not (await target(session, settings))[1]:
        raise ValueError("Explanation unavailable")
    return await _enqueue(session, conversation, settings, force)


def _release(row, status, code=None):
    row.status, row.error_code = status, code
    row.lease_until = row.lease_token = row.next_attempt_at = None


def published_run_join():
    return and_(
        AnalysisRun.id == Conversation.analysis_run_id, AnalysisRun.conversation_id == Conversation.id,
        AnalysisRun.source_revision == Conversation.analysis_source_revision,
        AnalysisRun.config_version == Conversation.analysis_config_version, AnalysisRun.state == "completed",
        AnalysisRun.schema_version == 2,
    )


async def claim(factory, cid):
    async with worker._transaction(factory) as db:
        chat = await db.scalar(select(Conversation).join(AnalysisRun, published_run_join())
                               .where(Conversation.id == cid).with_for_update(skip_locked=True))
        if not chat:
            return None
        settings = await db.get(ServiceSettings, 1, with_for_update={"read": True})
        if not settings or not _current(chat, settings):
            return None
        provider, config = await target(db, settings)
        if not config:
            return None
        # Under the parent lock, create missing work or reset only a stale identity.
        # A concurrent winner's live lease, completed result or retry limit is preserved.
        row = await _enqueue(db, chat, settings, force=False)
        now = unix_now()
        if not (row.status == "pending" and (row.next_attempt_at or 0) <= now
                or row.status in ("failed", "partial") and row.next_attempt_at is not None and row.next_attempt_at <= now
                or row.status == "processing" and row.lease_until is not None and row.lease_until <= now):
            return None
        if row.attempts >= settings.analysis_max_attempts:
            _release(row, "partial" if row.result is not None else "failed", row.error_code or "EXPLANATION_LEASE_EXPIRED")
            return None
        row.status, row.next_attempt_at, row.error_code = "processing", None, None
        row.attempts += 1
        row.lease_token, row.lease_until = uuid.uuid4().bytes, now + settings.analysis_lease_seconds
        db.expunge(provider)
        db.expunge(settings)
        return Job(cid, row.run_id, row.lease_token, settings.analysis_lease_seconds, row.checkpoint,
                   chat.analysis_result, config, provider, settings)


@asynccontextmanager
async def _owned(factory, job):
    async with worker._transaction(factory) as db:
        chat = await db.get(Conversation, job.conversation_id, with_for_update=True)
        settings = await db.get(ServiceSettings, 1, with_for_update={"read": True})
        _, config = await target(db, settings)
        row = await _locked(db, job.conversation_id)
        now = unix_now()
        if (not row or row.status != "processing" or row.lease_token != job.token
                or row.run_id != job.run_id or (row.lease_until or 0) <= now):
            yield None
            return
        if (not chat or config != job.target or not _current(chat, settings)
                or any(getattr(row, k) != v for k, v in _identity(chat, settings).items())):
            _release(row, "stale")
            row.checkpoint = row.result = row.completed_at = None
            yield None
            return
        row.lease_until = now + settings.analysis_lease_seconds
        yield row, settings


async def renew(factory, job):
    async with _owned(factory, job) as owned:
        return owned is not None


async def checkpoint(factory, job, progress):
    async with _owned(factory, job) as owned:
        if not owned:
            return False
        owned[0].checkpoint = progress
        return True


async def finish(factory, job, result):
    async with _owned(factory, job) as owned:
        if not owned:
            return False
        row, _ = owned
        _release(row, "completed")
        row.result, row.completed_at, row.checkpoint = result, unix_now(), None
        return True


async def fail(factory, job, code, result=None):
    """Only a sanitized error code and validated partial result may be stored."""
    async with _owned(factory, job) as owned:
        if not owned:
            return False
        row, settings = owned
        if result is not None:
            row.result = result
        _release(row, "partial" if row.result is not None else "failed", code)
        if row.attempts < settings.analysis_max_attempts:
            row.next_attempt_at = unix_now() + settings.analysis_interval_seconds
        return True

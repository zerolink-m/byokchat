"""Second-stage sweep over published numeric runs, independent of the numeric queue."""

import asyncio

from sqlalchemy import select

from byokchat.analysis import explanation_state as state
from byokchat.analysis import explanations_engine, worker
from byokchat.analysis.models import AnalysisExplanation, AnalysisPart, AnalysisRun
from byokchat.conversations.models import Conversation
from byokchat.generation.context import TokenBudget
from byokchat.providers import client
from byokchat.service_settings import ServiceSettings


class _LeaseLost(Exception):
    pass


async def _inputs(factory, job):
    async with factory() as db:
        run = await db.get(AnalysisRun, job.run_id)
        if not run or run.state != "completed" or run.conversation_id != job.conversation_id:
            raise _LeaseLost
        snapshot = run.budget
        entries = await worker._entries(db, job.conversation_id)
        rows = await db.execute(select(
            AnalysisPart.part_number, AnalysisPart.source_token_start, AnalysisPart.source_token_end,
            AnalysisPart.result,
        ).where(AnalysisPart.run_id == run.id, AnalysisPart.level == 0, AnalysisPart.state == "completed")
          .order_by(AnalysisPart.part_number))
        parts = [dict(row) for row in rows.mappings()]
        if not entries or not parts or len(parts) != run.parts_count or entries[-1]["id"] != run.last_message_id:
            raise ValueError("Incomplete analysis source")
    # Use the exact tokenizer of the saved part ranges, including byte estimation.
    tokenizer = None
    if not snapshot["estimated"]:
        tokenizer = await asyncio.to_thread(worker.tokenizer_for, job.target["model"], snapshot["tokenizer"])
        if tokenizer is None:
            raise ValueError("Missing analysis tokenizer")
    return entries, parts, TokenBudget(job.target["budget"]["maximum"], tokenizer)


async def _process(factory, job, timeout):
    entries, parts, budget = await _inputs(factory, job)
    limits = job.target["budget"]

    async def generate(messages):
        if budget.total(messages) > budget.maximum:
            raise ValueError("Explanation request exceeds budget")
        if not await state.renew(factory, job):
            raise _LeaseLost
        options = {"max_output_tokens": limits["output_tokens"],
                   "output_limit_parameter": limits["output_limit_parameter"]}
        return await client.generate(job.provider, job.target["model"], messages, options,
                                     allow_private=True, timeout=timeout)

    async def save_checkpoint(progress):
        if not await state.checkpoint(factory, job, progress):
            raise _LeaseLost

    result, status = await explanations_engine.generate_explanations(
        entries=entries, analysis_result=job.scores, parts=parts, settings=job.settings,
        budget=budget, generate=generate, checkpoint=job.checkpoint, save_checkpoint=save_checkpoint,
    )
    if status == "completed":
        await state.finish(factory, job, result)
    else:
        await state.fail(factory, job, "PROVIDER_INVALID_RESPONSE", result if status == "partial" else None)


async def _run(factory, job, timeout):
    task = asyncio.create_task(_process(factory, job, timeout))
    try:
        while not (await asyncio.wait([task], timeout=job.lease_seconds / 3))[0]:
            if not await state.renew(factory, job):
                return
        await task
    except _LeaseLost:
        return
    except client.ProviderError as exc:
        code = exc.code if exc.code in client.PROVIDER_CONNECTION_CODES else "PROVIDER_REQUEST_FAILED"
        await state.fail(factory, job, code)
    except ValueError:
        await state.fail(factory, job, "ANALYSIS_INVALID_INPUT")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def process_explanation_queue(session_factory, *, timeout=60):
    """Opt-in sweep: claim at most one batch, rechecking settings on each claim."""
    async with session_factory() as db:
        settings = await db.get(ServiceSettings, 1)
        interval = settings.analysis_interval_seconds if settings else 60
        if not (await state.target(db, settings))[1]:
            return interval
        ids = list(await db.scalars(select(Conversation.id).join(AnalysisRun, state.published_run_join()).outerjoin(
            AnalysisExplanation, AnalysisExplanation.conversation_id == Conversation.id,
        ).where(state.due(settings)).order_by(Conversation.id).limit(settings.analysis_batch_size)))
    for cid in ids:
        job = await state.claim(session_factory, cid)
        if job:
            await _run(session_factory, job, timeout)
    return interval

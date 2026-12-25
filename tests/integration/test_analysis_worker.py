import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.analysis import engine, worker
from byokchat.analysis.models import AnalysisPart, AnalysisRun
from byokchat.conversations.models import Conversation
from byokchat.db.metadata import metadata
from byokchat.messages.models import Message
from byokchat.providers import client
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings
from byokchat.users.models import User


def response(score=70):
    return json.dumps({
        "schema_version": 2,
        "absolute_scores": {"adult_content": score, "explicit_sexual_content": 0},
        "categories": {name: {"score": 0, "categories": dict.fromkeys(keys, 0)}
                       for name, keys in engine.CATEGORIES.items()},
    })


@pytest.fixture
async def queue(tmp_path, monkeypatch):
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'analysis.sqlite'}")
    factory = async_sessionmaker(db, expire_on_commit=False)
    generate = AsyncMock(return_value=response())
    monkeypatch.setattr(client, "generate", generate)
    monkeypatch.setattr(worker, "tokenizer_for", lambda *_: None)
    async with db.begin() as conn:
        await conn.run_sync(metadata.create_all)
    async with factory.begin() as session:
        session.add_all([
            User(id=1, role="admin", email="admin@example.test", password="unused"),
            User(id=2, email="user@example.test", password="unused"),
            Provider(id=1, user_id=1, models={"classifier": {}}, base_url="https://unused.invalid"),
            ServiceSettings(analysis_enabled=True, analysis_provider_id=1, analysis_model="classifier",
                            analysis_interval_seconds=25, analysis_max_attempts=2),
            Conversation(id=1, user_id=2, updated_at=100, memory="private", system_prompt="private"),
            Message(id=1, conversation_id=1, role="assistant", kind="greeting", content="hello"),
            Message(id=2, conversation_id=1, role="assistant", content="private", is_current=False),
            Message(id=3, conversation_id=1, role="user", content="last"),
            Message(id=4, conversation_id=1, role="assistant", kind="generation_error", content="private"),
            Message(id=5, conversation_id=1, role="assistant", content="middle", variant_group_id=2),
        ])
    try:
        yield factory, generate
    finally:
        await db.dispose()


async def test_publish_current_manual_and_config(queue):
    factory, generate = queue
    assert await worker.process_queue(factory, timeout=9) == 25
    provider, model, messages, options = generate.await_args.args
    assert provider.user_id == 1 and model == "classifier" and options["max_output_tokens"] == 1024
    assert generate.await_args.kwargs["timeout"] == 9
    assert [json.loads(m["content"])["content"] for m in messages[1:]] == ["hello", "middle", "last"]
    async with factory() as db:
        chat = await db.get(Conversation, 1)
        assert chat.updated_at == 100 and chat.analysis_status == "completed"
        assert chat.real_nsfw and not chat.nsfw_mode
        assert chat.analysis_last_message_id == 3 and chat.analysis_result["analyzed_tokens"] == 15
        assert chat.analysis_analyzed_revision == chat.analysis_source_revision
        run = await db.scalar(select(AnalysisRun))
        assert run.last_message_id == 3 and run.budget["estimated"] and run.lease_token is None
    await worker.process_queue(factory)
    assert generate.await_count == 1
    async with factory.begin() as db:
        (await db.get(Conversation, 1)).analysis_status = "pending"
    generate.return_value = response(0)
    await worker.process_queue(factory)
    async with factory.begin() as db:
        assert not (await db.get(Conversation, 1)).real_nsfw
        (await db.get(ServiceSettings, 1)).analysis_config_version += 1
    await worker.process_queue(factory)
    assert generate.await_count == 3


@pytest.mark.parametrize("case", ["disabled", "removed", "unavailable", "user_key", "budget", "empty"])
async def test_no_request(queue, case):
    factory, generate = queue
    async with factory.begin() as db:
        settings = await db.get(ServiceSettings, 1)
        provider = await db.get(Provider, 1)
        if case == "disabled":
            settings.analysis_enabled = False
        elif case == "removed":
            settings.analysis_provider_id = None
        elif case == "unavailable":
            provider.models = {"classifier": {"available": False}}
        elif case == "user_key":
            provider.user_id = 2
        elif case == "budget":
            settings.analysis_output_tokens = 4096
        else:
            db.add(Conversation(id=2, user_id=2, updated_at=100))
            (await db.get(Conversation, 1)).analysis_status = "paused"
    await worker.process_queue(factory)
    generate.assert_not_awaited()
    async with factory() as db:
        chat = await db.get(Conversation, 2 if case == "empty" else 1)
        assert chat.analysis_status == ("paused" if case == "empty" else "pending")
        assert chat.updated_at == 100


@pytest.mark.parametrize("change", ["revision", "configuration", "disable"])
async def test_stale_during_request(queue, change):
    factory, generate = queue

    async def mutate(*args, **kwargs):
        async with factory.begin() as db:
            settings = await db.get(ServiceSettings, 1)
            if change == "revision":
                (await db.get(Conversation, 1)).analysis_source_revision += 1
            elif change == "configuration":
                settings.analysis_config_version += 1
            else:
                settings.analysis_enabled = False
        return response()

    generate.side_effect = mutate
    await worker.process_queue(factory)
    async with factory() as db:
        chat = await db.get(Conversation, 1)
        assert chat.analysis_status == "pending" and chat.analysis_result is None
        assert (await db.scalar(select(AnalysisPart))).result is None
        assert (await db.scalar(select(AnalysisRun))).state == ("cancelled" if change == "disable" else "stale")


async def test_resume_only_missing_token_ranges(queue, monkeypatch):
    factory, generate = queue
    async with factory.begin() as db:
        (await db.get(Message, 3)).content = "a" * 6000
    generate.side_effect = [response(), client.ProviderError("secret", code="PROVIDER_TIMEOUT")]
    await worker.process_queue(factory)
    await worker.process_queue(factory)
    assert generate.await_count == 2
    async with factory() as db:
        chat = await db.get(Conversation, 1)
        assert chat.analysis_error == "PROVIDER_TIMEOUT" and chat.analysis_result is None
        assert chat.updated_at == 100 and chat.analysis_status == "failed"
        assert (await db.scalar(select(AnalysisRun))).state == "retry_wait"
        monkeypatch.setattr(worker, "unix_now", lambda: chat.analysis_next_attempt_at)
    generate.side_effect = None
    await worker.process_queue(factory)
    async with factory() as db:
        run = (await db.scalars(select(AnalysisRun))).one()
        rows = (await db.scalars(select(AnalysisPart).order_by(AnalysisPart.part_number))).all()
        assert run.state == "completed" and run.parts_count == len(rows) == generate.await_count - 1
        assert rows[0].attempts == 1 and rows[1].attempts == 2
        assert all(row.state == "completed" for row in rows)
        assert [row.source_token_start for row in rows] == [0] + [row.source_token_end for row in rows[:-1]]
        assert run.source_tokens == rows[-1].source_token_end == 6011


async def test_invalid_result_exhausts_retries_without_erasing_publication(queue, monkeypatch):
    factory, generate = queue
    await worker.process_queue(factory)
    async with factory.begin() as db:
        chat = await db.get(Conversation, 1)
        original = chat.analysis_result
        chat.analysis_status = "pending"
    generate.return_value = '{"private":"not valid"}'
    await worker.process_queue(factory)
    async with factory() as db:
        deadline = (await db.get(Conversation, 1)).analysis_next_attempt_at
    monkeypatch.setattr(worker, "unix_now", lambda: deadline)
    await worker.process_queue(factory)
    await worker.process_queue(factory)
    assert generate.await_count == 3
    async with factory() as db:
        chat = await db.get(Conversation, 1)
        assert chat.analysis_status == "failed" and chat.analysis_error == "PROVIDER_INVALID_RESPONSE"
        assert chat.analysis_attempts == 2 and chat.analysis_next_attempt_at is None
        assert chat.analysis_result == original and chat.real_nsfw


@pytest.mark.parametrize("late_error", [False, True])
async def test_expired_lease_reclaimed_and_old_worker_fenced(queue, late_error):
    factory, generate = queue
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args, **kwargs):
        if not started.is_set():
            started.set()
            await release.wait()
            if late_error:
                raise client.ProviderError("private")
            return response(100)
        return response(0)

    generate.side_effect = delayed
    old = asyncio.create_task(worker.process_queue(factory))
    await asyncio.wait_for(started.wait(), 3)
    await worker.process_queue(factory)
    assert generate.await_count == 1
    async with factory.begin() as db:
        (await db.get(Conversation, 1)).analysis_lease_until = 1
    await worker.process_queue(factory)
    release.set()
    await old
    async with factory() as db:
        chat = await db.get(Conversation, 1)
        assert chat.analysis_status == "completed" and not chat.real_nsfw
        assert (await db.scalars(select(AnalysisRun))).one().state == "completed"
        part = (await db.scalars(select(AnalysisPart))).one()
        assert part.attempts == 2 and part.result["absolute_scores"]["adult_content"] == 0

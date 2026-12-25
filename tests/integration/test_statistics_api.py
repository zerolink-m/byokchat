from types import SimpleNamespace

import httpx
import pytest
from cursedapi.fastapi import CursedAPI
from fastapi import Request
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.api.codes import register_application_codes
from byokchat.bots.models import Bot
from byokchat.conversations.models import Conversation
from byokchat.db.base import Base
from byokchat.messages.models import Message
from byokchat.providers.models import Provider
from byokchat.statistics import routes
from byokchat.statistics.models import UsageEvent
from byokchat.users.models import User


@pytest.fixture
async def statistics():
    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            models = [User, Provider, Bot, Conversation, Message, UsageEvent]
            await conn.run_sync(lambda db: Base.metadata.create_all(db, tables=[m.__table__ for m in models]))
        async with sessions.begin() as db:
            db.add(User(id=1, email="owner@example.com", password="test"))
            db.add_all([Bot(id=i, user_id=1, name=f"Bot {i}", description="", greeting="") for i in (1, 3)])
            db.add_all([
                Conversation(id=1, user_id=1, bot_id=1, origin_bot_id=1),
                Conversation(id=2, user_id=1, bot_id=None, origin_bot_id=2),
                Conversation(id=3, user_id=1, bot_id=None, origin_bot_id=None),
            ])
            for chat, kind, active in (
                (1, "text", True), (1, "text", False), (1, "greeting", True),
                (2, "text", True), (2, "generation_error", True), (3, "text", True),
            ):
                db.add(Message(conversation_id=chat, kind=kind, role="assistant", is_current=active, content="text"))
            for name, when, bot, amount in (
                ("collection_started", 5, None, 1), ("bot_created", 6, 1, 1),
                ("message_sent", 9, 1, 1), ("message_sent", 10, 1, 1),
                ("message_deleted", 11, 2, 4), ("message_deleted", 12, 2, 2),
                ("message_imported", 12, None, 7), ("bot_deleted", 13, 2, 1),
            ):
                key = name if name == "collection_started" else f"{name}:{when}"
                db.add(UsageEvent(event_type=name, event_key=key.encode(), created_at=when, bot_id=bot, amount=amount))

        async def principal(request: Request):
            return SimpleNamespace(role=request.headers.get("x-role", "admin"))

        api = CursedAPI(spec_version="1.2", principal=principal, session_factory=sessions)
        register_application_codes(api)
        routes.register(api)
        statements = []

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def count_queries(conn, cursor, statement, *args):
            statements.append(statement)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
            yield client, statements
    finally:
        await engine.dispose()


async def test_global_statistics_separate_live_counts_and_filtered_history(statistics):
    client, _ = statistics
    response = await client.get("/admin/statistics?from=10&to=12")
    stats = response.raise_for_status().json()["data"]["statistics"]
    assert stats["collection_started"] == 5
    assert stats["current"] == {"bots": 2, "conversations": 3, "messages": 3, "variants": 1}
    assert stats["totals"]["message_sent"] == 1
    assert stats["totals"]["message_deleted"] == 6
    assert stats["totals"]["message_imported"] == 7
    assert stats["totals"]["bot_deleted"] == 0
    all_time = (await client.get("/admin/statistics")).raise_for_status().json()["data"]["statistics"]
    assert all_time["totals"]["message_sent"] == 2
    assert "collection_started" not in all_time["totals"]


async def test_bot_page_batches_queries_and_includes_deleted_bots(statistics):
    client, statements = statistics
    path = "/admin/statistics/bots"
    first = (await client.get(path + "?limit=1")).raise_for_status().json()["data"]["statistics"]
    assert first["total"] == 3 and first["items"][0]["id"] == 1
    assert first["items"][0]["current"] == {"conversations": 1, "messages": 1, "variants": 1}
    query_count = len(statements)
    statements.clear()
    page = (await client.get(path + "?limit=2&offset=1&from=11&to=11")).raise_for_status().json()["data"]["statistics"]
    assert len(statements) == query_count
    assert (page["total"], page["limit"], page["offset"]) == (3, 2, 1)
    deleted, unused = page["items"]
    assert deleted["id"] == 2 and not deleted["exists"] and deleted["name"] is None
    assert deleted["current"] == {"conversations": 1, "messages": 1, "variants": 0}
    assert deleted["totals"]["message_deleted"] == 4
    assert deleted["totals"]["bot_deleted"] == 0
    assert unused["id"] == 3 and unused["exists"] and unused["name"] == "Bot 3"
    assert not any(unused["totals"].values()) and not any(unused["current"].values())
    detail = await client.get(path + "/2?from=11&to=11")
    assert detail.raise_for_status().json()["data"]["statistics"] == deleted
    empty = (await client.get(path + "?offset=3")).raise_for_status().json()["data"]["statistics"]
    assert empty["items"] == [] and empty["total"] == 3
    assert (await client.get(path + "/4")).status_code == 404


async def test_statistics_policy_validation_and_documentation(statistics):
    client, statements = statistics
    for suffix in ("", "/bots", "/bots/1"):
        path = "/admin/statistics" + suffix
        response = await client.get(path, headers={"x-role": "user"})
        assert response.status_code == 403 and response.json()["code"] == "181"
        assert (await client.get(path + "?from=12&to=11")).status_code == 422
    for suffix in ("?limit=0", "?limit=201", "?offset=-1", "/bad", "/0"):
        assert (await client.get("/admin/statistics/bots" + suffix)).status_code == 422
    assert not statements
    schema = (await client.get("/openapi.json")).raise_for_status().json()
    for suffix in ("", "/bots", "/bots/{object_id}"):
        route = schema["paths"]["/admin/statistics" + suffix]["get"]
        assert {"200", "401", "403", "422"} <= route["responses"].keys()
        assert {"from", "to"} <= {p["name"] for p in route["parameters"]}

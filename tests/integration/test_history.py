from types import SimpleNamespace

import pytest
from cursedapi import CursedError
from cursedapi.fastapi import CursedAPI
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from byokchat.api.codes import register_application_codes
from byokchat.bots.routes import register as register_bots
from byokchat.conversations.models import Conversation
from byokchat.conversations.routes import register as register_conversations
from byokchat.db.base import Base, unix_now
from byokchat.db.session import create_database
from byokchat.generation.models import GenerationRequest
from byokchat.generation.service import GenerationBusy
from byokchat.messages.models import Message
from byokchat.messages.routes import register as register_messages
from byokchat.providers.models import Provider
from byokchat.users.models import User


@pytest.fixture
async def history():
    engine, sessions = create_database("sqlite+aiosqlite://")
    assert Provider.__table__.metadata is Base.metadata
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions.begin() as session:
        session.add_all([
            User(id=1, email="creator@example.test", password="hash", role="user"),
            User(id=2, email="reader@example.test", password="hash", role="user"),
            User(id=3, email="admin@example.test", password="hash", role="admin"),
        ])

    async def principal(request: Request):
        value = request.headers.get("x-test-user")
        return SimpleNamespace(id=int(value), role="admin" if value == "3" else "user") if value else None

    api = CursedAPI(session_factory=sessions, principal=principal)
    register_application_codes(api)

    @api.map_exception(GenerationBusy)
    async def generation_conflict(ctx, exc):
        return CursedError(ctx.codes[exc.code], str(exc))

    register_bots(api)
    register_messages(api, register_conversations(api))
    app = FastAPI()
    app.mount("/v1", api.app)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, sessions
    finally:
        await engine.dispose()


def as_user(user_id: int) -> dict[str, str]:
    return {"x-test-user": str(user_id)}


async def create_bot(client, *, visibility="public", prompt=None, avatar=None):
    response = await client.post("/v1/bots", headers=as_user(1), json={"data": {"bot": {
        "name": "Scout",
        "description": "A traveler",
        "system_prompt": prompt,
        "greeting": "Hello!",
        "visibility": visibility,
        "avatar_url": avatar,
        "generation_settings": {"temperature": 0.7},
    }}})
    assert response.status_code == 201, response.text
    return response.json()["data"]["bot"]


async def create_conversation(client, bot_id):
    return await client.post("/v1/conversations", headers=as_user(2), json={
        "data": {"conversation": {"bot_id": bot_id}},
    })


async def test_bot_visibility_greeting_and_prompt_snapshot(history):
    client, sessions = history
    private = await create_bot(client, visibility="private")
    public = await create_bot(client, prompt="Carry a map.", avatar="https://images.example.test/map.png")

    assert (await client.get(f"/v1/bots/{private['id']}", headers=as_user(2))).status_code == 404
    assert (await client.get(f"/v1/bots/{private['id']}", headers=as_user(3))).status_code == 200
    assert (await create_conversation(client, private["id"])).status_code == 404
    assert public["avatar_url"] == f"/v1/bots/{public['id']}/avatar"
    assert public["avatar_source_url"] == "https://images.example.test/map.png"
    bot_path = f"/v1/bots/{public['id']}"
    viewer = await client.get(bot_path, headers=as_user(2))
    assert "avatar_source_url" not in viewer.json()["data"]["bot"]
    admin = await client.get(bot_path, headers=as_user(3))
    assert admin.json()["data"]["bot"]["avatar_source_url"] == public["avatar_source_url"]
    bot_list = await client.get("/v1/bots", headers=as_user(2))
    assert all("avatar_source_url" not in bot for bot in bot_list.json()["data"]["bots"])
    filtered = await client.get(bot_path, headers=as_user(2), params={"fields": "avatar_source_url,avatar_url"})
    assert filtered.json()["data"]["bot"] == {"avatar_url": public["avatar_url"]}

    created = await create_conversation(client, public["id"])
    assert created.status_code == 201, created.text
    conversation = created.json()["data"]["conversation"]
    detail = f"/v1/conversations/{conversation['id']}"
    assert conversation["system_prompt"] == "Carry a map."
    assert conversation["memory"] == ""

    patched = await client.patch(f"/v1/bots/{public['id']}", headers=as_user(1), json={
        "data": {"bot": {"system_prompt": None, "greeting": "Good bye!", "visibility": "private"}},
    })
    assert patched.status_code == 200, patched.text
    read = await client.get(detail, headers=as_user(2), params={"expand": "bot"})
    assert read.status_code == 200, read.text
    assert read.json()["data"]["conversation"]["bot"] is None
    assert read.json()["data"]["conversation"]["system_prompt"] == "Carry a map."
    assert (await client.get(detail, headers=as_user(1))).status_code == 404
    assert (await client.get(detail, headers=as_user(3))).status_code == 200

    response = await client.get(f"{detail}/messages", headers=as_user(2))
    assert response.status_code == 200, response.text
    greeting, = response.json()["data"]["messages"]
    assert (greeting["role"], greeting["kind"], greeting["content"]) == ("assistant", "greeting", "Hello!")
    async with sessions() as session:
        stored = await session.get(Conversation, conversation["id"])
        assert stored.generation_settings_snapshot == {"temperature": 0.7}


async def test_message_permissions_and_memory_invalidation(history):
    client, sessions = history
    bot = await create_bot(client)
    created = await create_conversation(client, bot["id"])
    assert created.status_code == 201, created.text
    ident = created.json()["data"]["conversation"]["id"]
    base = f"/v1/conversations/{ident}/messages"
    async with sessions.begin() as session:
        greeting_id = await session.scalar(select(Message.id).where(Message.conversation_id == ident))
        user = Message(conversation_id=ident, role="user", content="Where is the map?")
        session.add(user)
        await session.flush()
        assistant = Message(conversation_id=ident, reply_to_id=user.id, role="assistant", content="Here.")
        earlier = Message(
            conversation_id=ident, reply_to_id=user.id, role="assistant",
            content="There.", is_current=False,
        )
        session.add_all([assistant, earlier])
        await session.flush()
        assistant.variant_group_id = earlier.variant_group_id = assistant.id
        conversation = await session.get(Conversation, ident)
        conversation.memory = "Found the map."
        conversation.memory_through_id = assistant.id

    patch = {"data": {"message": {"content": "Edited."}}}
    for message_id, code in ((greeting_id, "390"), (user.id, "391")):
        forbidden = await client.patch(f"{base}/{message_id}", headers=as_user(2), json=patch)
        assert forbidden.status_code == 403 and forbidden.json()["code"] == code
    assert (await client.delete(f"{base}/{greeting_id}", headers=as_user(3))).status_code == 403
    assert (await client.patch(f"{base}/{assistant.id}", headers=as_user(1), json=patch)).status_code == 404

    versions = await client.get(f"/v1/conversations/{ident}/message-versions", headers=as_user(2))
    assert versions.status_code == 200, versions.text
    assert [item["id"] for item in versions.json()["data"]["messages"]] == [earlier.id]

    async with sessions.begin() as session:
        session.add(GenerationRequest(
            conversation_id=ident, idempotency_key=b"a", request_hash=bytes(32), state="running",
            lease_until=unix_now() + 60,
        ))
    blocked = await client.patch(f"{base}/{assistant.id}", headers=as_user(2), json=patch)
    assert blocked.status_code == 409, blocked.text
    blocked = await client.post(f"{base}/{earlier.id}/activate", headers=as_user(2))
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "384"
    async with sessions.begin() as session:
        task = await session.scalar(select(GenerationRequest))
        task.state = "failed"

    selected = await client.post(f"{base}/{earlier.id}/activate", headers=as_user(2))
    assert selected.status_code == 200, selected.text
    assert selected.json()["data"]["message"]["is_current"]
    async with sessions.begin() as session:
        stored = await session.get(Conversation, ident)
        assert (stored.memory, stored.memory_through_id) == ("", None)
        stored.memory, stored.memory_through_id = "Found the map.", assistant.id
    assert (await client.post(f"{base}/{assistant.id}/activate", headers=as_user(2))).status_code == 200

    response = await client.patch(f"{base}/{assistant.id}", headers=as_user(2), json=patch)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["message"]["content"] == "Edited."
    assert (await client.delete(f"{base}/{user.id}", headers=as_user(2))).status_code == 200
    async with sessions() as session:
        stored = await session.get(Conversation, ident)
        assert (stored.memory, stored.memory_through_id) == ("", None)
        assert await session.get(Message, user.id) is None


async def test_avatar_proxy_respects_bot_visibility(history, monkeypatch):
    client, _ = history
    source = "https://images.example.test/scout.png"
    bot = await create_bot(client, visibility="private", avatar=source)
    fetches = []

    async def load_avatar(url):
        fetches.append(url)
        return "image/png", b"image data"

    monkeypatch.setattr("byokchat.bots.routes.fetch_avatar", load_avatar)
    assert (await client.get(bot["avatar_url"], headers=as_user(2))).status_code == 404
    assert fetches == []
    response = await client.get(bot["avatar_url"], headers=as_user(1))
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cursed-code"] == "000"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.content == b"image data"
    assert fetches == [source]

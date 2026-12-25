import json
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.analysis import engine, worker
from byokchat.db.metadata import metadata
from byokchat.main import create_app
from byokchat.providers import client, routes
from byokchat.service_settings import ServiceSettings
from byokchat.settings import Settings
from byokchat.users.models import User


@pytest.fixture
async def api(tmp_path, monkeypatch):
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lifecycle.sqlite'}")
    factory = async_sessionmaker(db, expire_on_commit=False)
    try:
        async with db.begin() as conn:
            await conn.run_sync(metadata.create_all)
        async with factory.begin() as session:
            session.add(ServiceSettings())

        monkeypatch.setattr(routes, "discover_models", AsyncMock(side_effect=client.ProviderError("No catalog")))
        settings = Settings(database_url="mysql+asyncmy://unused@localhost/unused",
                            jwt_secret="analysis-test-secret-" * 2, background_jobs=False)
        app = create_app(settings, session_factory=factory)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/v1/") as api:
            yield api, factory
    finally:
        await db.dispose()


async def call(api, method, path, *, token=None, status=200, data=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = await api.request(method, path, headers=headers, json={"data": data} if data else None)
    assert response.status_code == status, response.text
    return response.json()["data"]


async def account(api, email):
    registered = await call(api, "POST", "auth/register", status=201, data={
        "email": email, "password": "test-only-password",
    })
    refreshed = await call(api, "POST", "auth/refresh", token=registered["refresh_token"])
    return refreshed["access_token"]


async def provider(api, token, model):
    created = await call(api, "POST", "providers", token=token, status=201, data={
        "provider": {"base_url": "https://93.184.216.34/v1", "models": {
            model: {"context_window": 16384, "max_input_tokens": 12288, "max_output_tokens": 2048},
        }},
    })
    return created["provider"]["id"]


def classification(score):
    return json.dumps({
        "schema_version": 2,
        "absolute_scores": {"adult_content": score, "explicit_sexual_content": 0},
        "categories": {name: {"score": 0, "categories": dict.fromkeys(keys, 0)}
                       for name, keys in engine.CATEGORIES.items()},
    })


async def test_edit_requeues_analysis_and_clears_real_nsfw(api, monkeypatch):
    api, factory = api
    generate = AsyncMock(side_effect=["First reply.", classification(80), classification(0)])
    monkeypatch.setattr(client, "generate", generate)
    admin = await account(api, "admin@example.com")
    async with factory.begin() as session:
        await session.execute(update(User).where(User.email == "admin@example.com").values(role="admin"))
    classifier = await provider(api, admin, "classifier")
    configured = await call(api, "PATCH", "admin/settings/analysis", token=admin, data={
        "analysis_enabled": True, "analysis_provider_id": classifier, "analysis_model": "classifier",
    })
    assert configured["settings"]["analysis_enabled"] is True

    user = await account(api, "reader@example.com")
    chat_provider = await provider(api, user, "chat-model")
    bot = await call(api, "POST", "bots", token=user, status=201, data={
        "bot": {"name": "Guide", "description": "Ranger", "greeting": "Hi!", "system_prompt": "Be brief."},
    })
    created = await call(api, "POST", "conversations", token=user, status=201, data={
        "conversation": {"bot_id": bot["bot"]["id"]},
    })
    path = f"conversations/{created['conversation']['id']}"

    async def read_chat():
        return (await call(api, "GET", path, token=user))["conversation"]

    sent = await call(api, "POST", f"{path}/messages", token=user, status=201, data={
        "message": {"provider_id": chat_provider, "model": "chat-model", "content": "Hello."},
    })
    reply_id = sent["assistant_message"]["id"]
    pending = await read_chat()
    assert pending["analysis_status"] == "pending" and not pending["analysis_is_current"]
    assert pending["analysis_source_revision"] > created["conversation"]["analysis_source_revision"]

    await worker.process_queue(factory)
    first = await read_chat()
    assert first["analysis_status"] == "completed" and first["analysis_is_current"]
    assert first["analysis_analyzed_revision"] == pending["analysis_source_revision"]
    assert first["analysis_last_message_id"] == reply_id
    assert first["analysis_result"]["absolute_scores"]["adult_content"] == 80
    assert first["real_nsfw"] is True and first["nsfw_mode"] is False

    await call(api, "PATCH", f"{path}/messages/{reply_id}", token=user, data={
        "message": {"content": "Edited reply."},
    })
    stale = await read_chat()
    assert stale["analysis_status"] == "pending" and not stale["analysis_is_current"]
    assert stale["analysis_source_revision"] > first["analysis_source_revision"]
    assert stale["analysis_result"] == first["analysis_result"] and stale["real_nsfw"] is True

    await worker.process_queue(factory)
    second = await read_chat()
    assert second["analysis_status"] == "completed" and second["analysis_is_current"]
    assert second["analysis_analyzed_revision"] == stale["analysis_source_revision"]
    assert second["analysis_result"]["absolute_scores"]["adult_content"] == 0
    assert second["real_nsfw"] is False

    chat, original, edited = generate.await_args_list
    assert (chat.args[0].id, chat.args[1]) == (chat_provider, "chat-model")
    for request, reply in ((original, "First reply."), (edited, "Edited reply.")):
        assert (request.args[0].id, request.args[1]) == (classifier, "classifier")
        assert [json.loads(m["content"])["content"] for m in request.args[2][1:]] == ["Hi!", "Hello.", reply]

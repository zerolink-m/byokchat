from types import SimpleNamespace

import pytest
from cursedapi.fastapi import CursedAPI
from fastapi import Request
from httpx import ASGITransport, AsyncClient

from byokchat.analysis.models import AnalysisRun
from byokchat.analysis.routes import register
from byokchat.api.codes import register_application_codes
from byokchat.conversations.models import Conversation
from byokchat.conversations.routes import register as conversations
from byokchat.db.metadata import metadata
from byokchat.db.session import create_database
from byokchat.messages.models import Message
from byokchat.messages.routes import register as messages
from byokchat.providers.models import Provider
from byokchat.providers import routes as providers
from byokchat.generation import settings as generation_settings
from byokchat.service_settings import ServiceSettings
from byokchat.users.models import User


SETTINGS = "/admin/settings/analysis"
CHAT = "/conversations/1"
ANALYZE = CHAT + "/analyze"
ADMIN = {"x-id": "3"}
CONFIG = {"analysis_enabled": True, "analysis_provider_id": 3, "analysis_model": "test/model"}


@pytest.fixture
async def analysis_api():
    engine, sessions = create_database("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    async with sessions.begin() as db:
        for uid in (1, 2, 3):
            db.add(User(id=uid, email=f"{uid}@example.test", password="hash", role="admin" if uid == 3 else "user"))
        await db.flush()
        for uid in (1, 3):
            db.add(Provider(id=uid, user_id=uid, base_url="https://example.test/v1", auth_key="do-not-return",
                            models={"test/model": {}, "hidden": {"available": False}}))
        db.add(ServiceSettings())
        db.add(Conversation(id=1, user_id=1, updated_at=100, analysis_analyzed_revision=1,
                            analysis_config_version=1, analysis_status="completed", real_nsfw=True,
                            analysis_result={"schema_version": 1, "categories": {"adult_content": 80}}))
        await db.flush()
        for mid in (1, 2):
            db.add(Message(id=mid, conversation_id=1, variant_group_id=1, role="assistant",
                           content="reply", is_current=mid == 1))

    async def principal(request: Request):
        uid = int(request.headers.get("x-id", 1))
        return SimpleNamespace(id=uid, role="admin" if uid == 3 else "user")

    api = CursedAPI(session_factory=sessions, principal=principal)
    register_application_codes(api)
    parent = conversations(api)
    messages(api, parent)
    register(api, parent)
    providers.register(api)
    generation_settings.register(api)
    try:
        async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test") as client:
            yield client, sessions
    finally:
        await engine.dispose()


async def test_settings_validate_and_version(analysis_api):
    client, _ = analysis_api
    assert (await client.get(SETTINGS)).status_code == 403
    assert (await client.patch(SETTINGS, json={"data": CONFIG})).status_code == 403
    read = await client.get(SETTINGS, headers=ADMIN)
    initial = read.json()["data"]["settings"]
    assert initial["analysis_schema_version"] == 2 and not initial["analysis_enabled"]
    assert "id" not in initial and "generation_defaults" not in initial
    for invalid in [CONFIG | {"analysis_provider_id": 1}, CONFIG | {"analysis_model": "hidden"},
                    CONFIG | {"analysis_output_tokens": 5000}, {"analysis_batch_size": 0},
                    {"analysis_config_version": 7}, {"analysis_model": "bad id"},
                    {"real_nsfw_rules": {"adult_content": True}}, {"analysis_enabled": None}]:
        assert 400 <= (await client.patch(SETTINGS, headers=ADMIN, json={"data": invalid})).status_code < 500

    async def patch(values):
        response = await client.patch(SETTINGS, headers=ADMIN, json={"data": values})
        assert response.status_code == 200 and "do-not-return" not in response.text, response.text
        return response.json()["data"]["settings"]

    assert (await client.get(CHAT)).json()["data"]["conversation"]["analysis_is_current"]
    assert (await patch(CONFIG))["analysis_config_version"] == 2
    assert (await patch(CONFIG | {"analysis_interval_seconds": 9}))["analysis_config_version"] == 2
    result = await patch({"real_nsfw_rules": {"adult_content": 0}})
    assert result["analysis_config_version"] == 3
    assert result["real_nsfw_rules"] == {"adult_content": 0, "explicit_sexual_content": 50}
    assert (await patch({"analysis_enabled": False}))["analysis_config_version"] == 3
    stale = (await client.get(CHAT)).json()["data"]["conversation"]
    assert stale["analysis_analyzed"] and not stale["analysis_is_current"] and stale["real_nsfw"]
    assert stale["analysis_result"]["schema_version"] == 1 and stale["updated_at"] == 100


async def test_manual_queue_and_history(analysis_api):
    client, sessions = analysis_api
    assert (await client.post(ANALYZE, headers={"x-id": "2"})).status_code == 403
    assert (await client.post(ANALYZE)).status_code == 403
    assert (await client.post(ANALYZE, headers=ADMIN)).status_code == 400
    await client.patch(SETTINGS, headers=ADMIN, json={"data": CONFIG})
    for _ in range(2):
        queued = await client.post(ANALYZE, headers=ADMIN)
        assert queued.status_code == 202, queued.text
        assert queued.json()["data"]["analysis"] == {"conversation_id": 1, "status": "pending", "source_revision": 1}
    async with sessions.begin() as db:
        chat = await db.get(Conversation, 1)
        assert chat.updated_at == 100
        chat.analysis_status, chat.analysis_lease_until = "processing", 9999999999
        db.add(AnalysisRun(id=1, conversation_id=1, source_revision=1, config_version=2, provider_id=3,
                           model="test/model", prompt_version=1, schema_version=2, budget={}, lease_token=b"x" * 16))
    assert (await client.post(ANALYZE, headers=ADMIN)).status_code == 409
    base = CHAT + "/messages/"
    for mid, content in ((1, "reply"), (2, "new")):
        assert (await client.patch(base + str(mid), json={"data": {"message": {"content": content}}})).status_code == 200
    assert (await client.post(base + "1/activate")).status_code == 200
    assert (await client.post(ANALYZE, headers=ADMIN)).status_code == 409
    assert (await client.post(base + "2/activate")).status_code == 200
    async with sessions() as db:
        chat = await db.get(Conversation, 1)
        assert chat.analysis_source_revision == 2 and chat.analysis_status == "pending"
        run = await db.get(AnalysisRun, 1)
        assert run.state == "stale" and run.lease_token is None
    assert (await client.delete(base + "1")).is_success
    assert (await client.delete(base + "2")).is_success
    async with sessions() as db:
        assert (await db.get(Conversation, 1)).analysis_source_revision == 3


async def test_selected_model_and_fallback_invalidation(analysis_api):
    client, sessions = analysis_api
    async with sessions.begin() as db:
        settings = await db.get(ServiceSettings, 1)
        settings.analysis_provider_id, settings.analysis_model = 3, "test/model"

    async def patch(path, data, version):
        result = await client.patch(path, headers=ADMIN, json={"data": data})
        assert result.status_code == 200, result.text
        async with sessions() as db:
            assert (await db.get(ServiceSettings, 1)).analysis_config_version == version
            chat = await db.get(Conversation, 1)
            assert chat.analysis_is_current == (version == 1)
            assert chat.updated_at == 100 and chat.analysis_source_revision == 1

    model = {"model_id": "test/model", "settings": {"max_input_tokens": 5000}}
    await patch("/providers/1/models/settings", model, 1)
    await patch("/providers/3/models/settings", model | {"settings": {"temperature": 1}}, 1)
    await patch("/providers/3/models/settings", model, 2)
    await patch("/admin/settings/generation", {"max_input_tokens": 4900}, 2)
    await patch("/admin/settings/generation", {"context_window": 10000}, 3)
    await patch("/providers/3", {"provider": {"response_type": "responses"}}, 4)
    assert (await client.delete("/providers/3", headers=ADMIN)).is_success
    async with sessions() as db:
        settings = await db.get(ServiceSettings, 1)
        assert settings.analysis_provider_id is None and settings.analysis_config_version == 5

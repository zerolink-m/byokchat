import asyncio
import json
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.db.metadata import metadata
from byokchat.db.session import create_database
from byokchat.main import create_app
from byokchat.providers import client as provider_client
from byokchat.providers import routes as provider_routes
from byokchat.settings import Settings


@pytest.fixture
async def api(tmp_path, monkeypatch):
    mysql_url = os.environ.get("BYOKCHAT_TEST_MYSQL_URL")
    settings = Settings(
        database_url=mysql_url or "mysql+asyncmy://unused@localhost/unused",
        jwt_secret="chat-integration-test-secret-" * 2,
        background_jobs=False,
        memory_max_tokens=96,
    )
    if mysql_url:
        engine, factory = create_database(mysql_url)
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chat.sqlite'}")

        @event.listens_for(engine.sync_engine, "connect")
        def foreign_keys(connection, record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)

    async def unavailable(*args, **kwargs):
        raise provider_client.ProviderError("Provider does not offer a catalog.")

    monkeypatch.setattr(provider_routes, "discover_models", unavailable)
    app = create_app(settings, session_factory=factory)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client
    finally:
        await engine.dispose()


async def call(api, method, path, *, status=200, data=None, token=None, key=None):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if key:
        headers["Idempotency-Key"] = key
    kwargs = {} if data is None else {"json": {"data": data}}
    response = await api.request(method, "/v1" + path, headers=headers, **kwargs)
    assert response.status_code == status, response.text
    assert response.headers["cursed-version"] == "1.2"
    return response.json()


async def setup_chat(api):
    account = await call(api, "POST", "/auth/register", status=201, data={
        "email": f"reader-{uuid4().hex}@example.com",
        "password": "test-only-password",
    })
    assert set(account["data"]) == {"refresh_token"}
    refresh = account["data"]["refresh_token"]
    await call(api, "GET", "/users/me", status=401, token=refresh)
    access = (await call(api, "POST", "/auth/refresh", token=refresh))["data"]["access_token"]
    provider = (await call(api, "POST", "/providers", status=201, token=access, data={
        "provider": {"base_url": "https://93.184.216.34/v1", "models": {
            "test-model": {"context_window": 1050, "max_input_tokens": 900, "max_output_tokens": 100},
        }},
    }))["data"]["provider"]
    bot = (await call(api, "POST", "/bots", status=201, token=access, data={
        "bot": {"name": "Lina", "description": "Ranger", "greeting": "Hi!",
                "system_prompt": "You are Lina."},
    }))["data"]["bot"]
    conversation = (await call(api, "POST", "/conversations", status=201, token=access, data={
        "conversation": {"bot_id": bot["id"]},
    }))["data"]["conversation"]
    return access, bot["id"], conversation["id"], {"provider_id": provider["id"], "model": "test-model"}


async def test_generation_replay_failure_and_retry_after_bot_deletion(api, monkeypatch):
    calls = []
    long_reply = "The map is in my bag. " * 3500

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        if len(calls) == 2:
            raise provider_client.ProviderError(code="PROVIDER_TIMEOUT")
        return "I found the map." if len(calls) == 1 else long_reply

    monkeypatch.setattr(provider_client, "generate", generate)
    access, bot_id, conversation, selection = await setup_chat(api)
    path = f"/conversations/{conversation}/messages"
    greeting = (await call(api, "GET", path, token=access))["data"]["messages"][0]
    assert greeting["content"] == "Hi!"
    await call(api, "DELETE", f"/bots/{bot_id}", token=access)
    input_body = {"message": {**selection, "content": "Did you find it?"}}
    first = await call(api, "POST", path, status=201, token=access, data=input_body, key="send-1")
    replay = await call(api, "POST", path, status=201, token=access, data=input_body, key="send-1")
    assert replay["metadata"]["idempotency_replay"] is True
    assert replay["data"] == first["data"]
    assert len(calls) == 1
    assert calls[0][0]["role"] == "system"
    assert calls[0][0]["content"].startswith("Safe mode is enabled.")
    assert calls[0][0]["content"].endswith("You are Lina.")

    first_id = first["data"]["assistant_message"]["id"]
    regen = f"{path}/{first_id}/regenerate"
    error = await call(api, "POST", regen, status=502, token=access, data=selection, key="failed")
    assert error["code"] == "403"
    assert error["data"]["assistant_message"]["kind"] == "generation_error"
    assert error["data"]["assistant_message"]["error_code"] == error["code"]
    assert error["data"]["assistant_message"]["content"].startswith("GENERATION ERROR:")
    repeated_error = await call(api, "POST", regen, status=502, token=access, data=selection, key="failed")
    assert repeated_error["code"] == error["code"]
    assert repeated_error["metadata"]["idempotency_replay"]
    stored_error = await call(api, "GET", f"{path}/{error['data']['assistant_message']['id']}", token=access)
    assert stored_error["data"]["message"]["error_code"] == "403"
    retry = await call(api, "POST", regen, status=201, token=access, data=selection, key="retry")
    assert retry["data"]["assistant_message"]["content"] == long_reply
    versions = await call(api, "GET", f"/conversations/{conversation}/message-versions", token=access)
    assert [entry["id"] for entry in versions["data"]["messages"]] == [first_id]
    assert all("GENERATION ERROR" not in item["content"] for item in calls[-1])


async def test_parallel_send_and_lazy_memory(api, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            entered.set()
            await release.wait()
        if messages[0]["content"].startswith("Summarize"):
            return "Lina is in the library."
        return "a" * 105

    monkeypatch.setattr(provider_client, "generate", generate)
    access, _, conversation, selection = await setup_chat(api)
    path = f"/conversations/{conversation}/messages"
    body = {"message": {**selection, "content": "x" * 150}}
    first = asyncio.create_task(call(api, "POST", path, status=201, token=access, data=body))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        blocked = await call(api, "POST", path, status=409, token=access, data=body)
        assert blocked["code"] == "384"
    finally:
        release.set()
        await first
    assert len(calls) == 1
    await call(api, "POST", path, status=201, token=access, data=body)
    await call(api, "POST", path, status=201, token=access, data=body)
    chat = (await call(api, "GET", f"/conversations/{conversation}", token=access))["data"]["conversation"]
    assert chat["memory"] == "Lina is in the library."
    assert any("Lina is in the library." in entry["content"] for entry in calls[-1])
    assert any("Keep the summary non-graphic" in messages[0]["content"] for messages in calls)


async def test_reply_variants_share_position_and_only_main_can_regenerate(api, monkeypatch):
    calls = []

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        return f"Reply {len(calls)}"

    monkeypatch.setattr(provider_client, "generate", generate)
    access, _, conversation, selection = await setup_chat(api)
    path = f"/conversations/{conversation}/messages"

    async def send(content):
        return (await call(api, "POST", path, status=201, token=access, data={
            "message": {**selection, "content": content},
        }))["data"]

    async def regenerate(message, *, status=201):
        return await call(api, "POST", f"{path}/{message['id']}/regenerate",
                          status=status, token=access, data=selection)

    first = (await send("First question."))["assistant_message"]
    second = (await regenerate(first))["data"]["assistant_message"]
    third = (await regenerate(second))["data"]["assistant_message"]
    assert {item["variant_group_id"] for item in (first, second, third)} == {first["id"]}
    assert first["position"] == second["position"] == third["position"]
    assert (await regenerate(first, status=409))["code"] == "385"
    await call(api, "POST", f"{path}/{first['id']}/activate", token=access)
    await call(api, "POST", f"{path}/{first['id']}/activate", token=access)
    assert len(calls) == 3
    variants = (await call(api, "GET", f"{path}/{third['id']}/variants", token=access))["data"]
    assert variants["main_message"]["id"] == first["id"]
    assert {item["id"] for item in variants["alternatives"]} == {second["id"], third["id"]}
    assert all(not item["is_current"] for item in variants["alternatives"])
    assert (await regenerate(third, status=409))["code"] == "385"
    fourth = (await regenerate(first))["data"]["assistant_message"]
    assert fourth["is_current"] and fourth["variant_group_id"] == first["variant_group_id"]

    later = await send("Later question.")
    await call(api, "POST", f"{path}/{second['id']}/activate", token=access)
    messages = (await call(api, "GET", path, token=access))["data"]["messages"]
    assert [item["id"] for item in messages][-3:] == [
        second["id"], later["user_message"]["id"], later["assistant_message"]["id"],
    ]
    assert (await regenerate(second, status=409))["code"] == "386"
    await send("Final question.")
    context = [item["content"] for item in calls[-1]]
    assert context.index("Reply 2") < context.index("Later question.")
    assert not {"Reply 1", "Reply 3", "Reply 4"}.intersection(context)
    response = await api.patch(
        f"/v1{path}/bulk/{messages[0]['id']},{second['id']}",
        headers={"Authorization": f"Bearer {access}"},
        json={"data": {"messages": [{"content": "One"}, {"content": "Two"}]},
              "options": {"partial_allowed": True}},
    )
    assert response.status_code == 200, response.text
    partial = response.json()["data"]["messages"]
    assert partial["failed"][0]["error"]["code"] == "390"
    assert partial["succeeded"][0]["id"] == second["id"]


async def test_openrouter_catalog_enables_generation_without_manually_entered_limits(api, monkeypatch):
    requests = []

    def upstream(request):
        requests.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{
                "id": "test-model", "name": "Imported model", "context_length": 1_000_000,
                "top_provider": {"context_length": 900_000, "max_completion_tokens": 65536},
                "supported_parameters": ["temperature", "max_tokens"],
                "default_parameters": {"temperature": 1},
                "architecture": {"tokenizer": "Other", "output_modalities": ["text"]},
                "pricing": {"prompt": "0", "completion": "0"},
            }]})
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        assert payload["max_tokens"] == 4096
        assert "max_completion_tokens" not in payload
        return httpx.Response(200, json={"choices": [{"message": {"content": "Imported model works."}}]})

    @asynccontextmanager
    async def guarded_client(*args, **kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            yield client

    monkeypatch.setattr(provider_client, "guarded_client", guarded_client)
    monkeypatch.setattr(provider_routes, "discover_models", provider_client.discover_models)
    token, _, conversation, selection = await setup_chat(api)
    imported = (await call(api, "POST", "/providers", status=201, token=token, data={
        "provider": {"base_url": "https://93.184.216.34/v1"},
    }))["data"]["provider"]
    model = imported["models"][selection["model"]]
    assert model["context_window"] == model["max_input_tokens"] == 900_000
    assert model["max_output_tokens"] == 65_536
    assert model["catalog"]["tokenizer_label"] == "Other"
    assert model["catalog"]["pricing"]["prompt"] == "0"
    result = await call(api, "POST", f"/conversations/{conversation}/messages", status=201, token=token,
                        data={"message": {"provider_id": imported["id"], "model": selection["model"],
                                          "content": "Test automatic settings."}})
    assert result["data"]["assistant_message"]["content"] == "Imported model works."
    assert len(requests) == 3
    unavailable = await call(
        api, "POST", f"/conversations/{conversation}/messages", status=422, token=token,
        data={"message": {"provider_id": imported["id"], "model": "not-listed", "content": "test"}},
    )
    assert unavailable["code"] == "392"


async def test_nsfw_preference_is_inherited_and_checked_on_generation(api, monkeypatch):
    prompts = []

    async def generate(provider, model, messages, options, **kwargs):
        prompts.append(messages[0]["content"])
        return "The story continues."

    monkeypatch.setattr(provider_client, "generate", generate)
    token, bot, conversation, selection = await setup_chat(api)
    assert (await call(api, "GET", "/users/me", token=token))["data"]["user"]["nsfw_mode"] is False
    path = f"/conversations/{conversation}"
    assert (await call(api, "GET", path, token=token))["data"]["conversation"]["nsfw_mode"] is False

    async def set_account(mode):
        profile = await call(api, "PATCH", "/users/me", token=token, data={"nsfw_mode": mode})
        assert profile["data"]["user"]["nsfw_mode"] is mode

    async def set_chat(path, mode, *, status=200):
        return await call(api, "PATCH", path, token=token, status=status,
                          data={"conversation": {"nsfw_mode": mode}})

    async def send(path, *, status=201):
        return await call(api, "POST", path + "/messages", token=token, status=status,
                          data={"message": {**selection, "content": "Continue the story."}})

    assert (await set_chat(path, True, status=403))["code"] == "426"
    await set_account(True)
    await send(path)  # An existing safe conversation keeps its stored preference.
    assert prompts[-1].startswith("Safe mode is enabled.")

    chat = (await call(api, "POST", "/conversations", status=201, token=token,
                       data={"conversation": {"bot_id": bot}}))["data"]["conversation"]
    assert chat["nsfw_mode"] is True
    inherited_path = f"/conversations/{chat['id']}"
    response = await send(inherited_path)
    assert prompts[-1].startswith("Mature themes are allowed within the provider's rules.")
    assert prompts[-1].endswith("You are Lina.")

    await set_account(False)
    assert (await set_chat(inherited_path, False, status=403))["code"] == "426"
    assistant_id = response["data"]["assistant_message"]["id"]
    await call(api, "POST", f"{inherited_path}/messages/{assistant_id}/regenerate", status=201,
               token=token, data=selection)
    assert prompts[-1].startswith("Safe mode is enabled.")
    saved = (await call(api, "GET", inherited_path, token=token))["data"]["conversation"]
    assert saved["nsfw_mode"] is True and saved["system_prompt"] == "You are Lina."

    await set_account(True)
    assert (await set_chat(inherited_path, False))["data"]["conversation"]["nsfw_mode"] is False
    await send(inherited_path)
    assert prompts[-1].startswith("Safe mode is enabled.")

    too_large = await call(api, "POST", inherited_path + "/messages", token=token, status=422,
                           data={"message": {**selection, "content": "x" * 700}})
    assert too_large["code"] == "395"
    assert len(prompts) == 4


async def test_account_prompt_applies_to_existing_chats_and_can_be_cleared(api, monkeypatch):
    prompts = []

    async def generate(provider, model, messages, options, **kwargs):
        prompts.append(messages[0]["content"])
        return "The story continues."

    monkeypatch.setattr(provider_client, "generate", generate)
    token, _, first_id, selection = await setup_chat(api)
    bot = (await call(api, "POST", "/bots", status=201, token=token, data={"bot": {
        "name": "Kai", "description": "A scout", "greeting": "Hi!", "system_prompt": "You are Kai.",
    }}))["data"]["bot"]
    second_id = (await call(api, "POST", "/conversations", status=201, token=token,
                            data={"conversation": {"bot_id": bot["id"]}}))["data"]["conversation"]["id"]
    assert (await call(api, "GET", "/users/me", token=token))["data"]["user"]["prompt"] is None
    await call(api, "PATCH", "/users/me", token=token, status=422, data={"nsfw_mode": None})
    account_prompt = "Write a short reply with one atmospheric sentence."
    profile = (await call(api, "PATCH", "/users/me", token=token,
                          data={"prompt": account_prompt}))["data"]["user"]
    assert profile["prompt"] == account_prompt and profile["nsfw_mode"] is False

    async def send(identifier):
        return await call(api, "POST", f"/conversations/{identifier}/messages", status=201, token=token,
                          data={"message": {**selection, "content": "What do you see?"}})

    first = await send(first_id)
    await send(second_id)
    assert prompts[0].index("Safe mode is enabled.") < prompts[0].index(account_prompt)
    assert prompts[0].index(account_prompt) < prompts[0].index("You are Lina.")
    assert account_prompt in prompts[1] and prompts[1].endswith("You are Kai.")

    updated_prompt = "Focus only on what changes in the scene."
    await call(api, "PATCH", "/users/me", token=token, data={"prompt": updated_prompt})
    assistant_id = first["data"]["assistant_message"]["id"]
    await call(api, "POST", f"/conversations/{first_id}/messages/{assistant_id}/regenerate",
               token=token, status=201, data=selection)
    assert updated_prompt in prompts[-1] and account_prompt not in prompts[-1]

    cleared = (await call(api, "PATCH", "/users/me", token=token, data={"prompt": None}))["data"]["user"]
    assert cleared["prompt"] is None and cleared["nsfw_mode"] is False
    await send(second_id)
    assert "Account instructions" not in prompts[-1]

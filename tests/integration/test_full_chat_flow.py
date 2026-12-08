import asyncio
import json
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.db.metadata import metadata
from byokchat.db.session import create_database
from byokchat.conversations.models import Conversation
from byokchat.db.base import unix_now
from byokchat.generation import service as generation_service
from byokchat.generation.models import GenerationRequest
from byokchat.generation.prompt_rules import PROMPT_RULES
from byokchat.messages.models import Message
from byokchat.main import create_app
from byokchat.providers import client as provider_client
from byokchat.providers import routes as provider_routes
from byokchat.settings import Settings
from byokchat.users.models import User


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
            "test-model": {"context_window": 1700, "max_input_tokens": 1550, "max_output_tokens": 100},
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


async def test_prompt_templates_are_private_and_can_be_edited_and_deleted(api):
    token, _, _, _ = await setup_chat(api)
    other, _, _, _ = await setup_chat(api)
    other_user = (await call(api, "GET", "/users/me", token=other))["data"]["user"]["id"]
    path = "/prompt-templates"
    await call(api, "GET", path, status=401)

    async def create(values, status=201):
        return await call(api, "POST", path, status=status, token=token, data={"prompt_template": values})

    for fields in ({"name": " "}, {"name": "x" * 129}, {"text": "x" * 16_001}, {"user_id": other_user}):
        await create({"name": "Details", "text": "Describe the shore.", **fields}, status=422)
    template = (await create({"name": " Details ", "text": "Describe the shore."}))["data"]["prompt_template"]
    assert set(template) == {"id", "user_id", "name", "text", "added_at", "updated_at"}
    assert template["user_id"] != other_user and template["name"] == "Details"
    target = f"{path}/{template['id']}"
    assert (await call(api, "GET", target, token=token))["data"]["prompt_template"] == template
    assert (await call(api, "GET", path, token=token))["data"]["prompt_templates"] == [template]

    async with api._transport.app.state.session_factory.begin() as session:
        await session.execute(update(User).where(User.id == other_user).values(role="admin"))
    assert (await call(api, "GET", path, token=other))["data"]["prompt_templates"] == []
    await call(api, "GET", target, token=other, status=404)
    await call(api, "PATCH", target, token=other, status=404, data={"prompt_template": {"name": "Hidden"}})
    await call(api, "DELETE", target, token=other, status=404)
    await call(api, "PATCH", target, token=token, status=422, data={"prompt_template": {"text": None}})
    changed = (await call(api, "PATCH", target, token=token, data={
        "prompt_template": {"text": "Describe it in more detail. 🌊"},
    }))["data"]["prompt_template"]
    assert changed["text"] == "Describe it in more detail. 🌊"
    assert changed["name"] == template["name"] and changed["added_at"] == template["added_at"]
    assert changed["updated_at"] >= template["updated_at"]
    await call(api, "DELETE", target, token=token)
    await call(api, "GET", target, token=token, status=404)


async def test_generation_prompt_is_scoped_to_one_request(api, monkeypatch):
    calls = []

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        assert "prompt" not in options
        return "The light moved."

    monkeypatch.setattr(provider_client, "generate", generate)
    token, _, conversation, selection = await setup_chat(api)
    account_prompt = "Keep the scene dark."
    await call(api, "PATCH", "/users/me", token=token, data={
        "prompt": account_prompt, "prompt_rules_default": False, "prompt_rule_overrides": {"short_replies": True},
    })
    path = f"/conversations/{conversation}/messages"
    message = {**selection, "content": "Look across the street."}
    for invalid in ("  ", "x" * 16_001):
        await call(api, "POST", path, token=token, status=422, data={"message": {**message, "prompt": invalid}})
    over_budget = await call(api, "POST", path, token=token, status=422, data={
        "message": {**message, "prompt": "é" * 800},
    })
    assert over_budget["code"] == "395" and not calls
    assert len((await call(api, "GET", path, token=token))["data"]["messages"]) == 1

    send_prompt, regenerate_prompt, continue_prompt = (
        "Describe the street.", "Focus on the sound.", "Add a sudden flash.",
    )
    body = {"message": {**message, "prompt": send_prompt}}
    sent = await call(api, "POST", path, token=token, status=201, key="with-prompt", data=body)
    replay = await call(api, "POST", path, token=token, status=201, key="with-prompt", data=body)
    assert replay["metadata"]["idempotency_replay"] and replay["data"] == sent["data"]
    conflict = await call(api, "POST", path, token=token, status=409, key="with-prompt", data={
        "message": {**message, "prompt": regenerate_prompt},
    })
    assert conflict["code"] == "250" and len(calls) == 1
    assert sent["data"]["user_message"]["content"] == message["content"]

    first = sent["data"]["assistant_message"]["id"]
    regenerated = await call(api, "POST", f"{path}/{first}/regenerate", token=token, status=201, data={
        **selection, "prompt": regenerate_prompt,
    })
    second = regenerated["data"]["assistant_message"]["id"]
    continued = await call(api, "POST", f"{path}/{second}/continue", token=token, data={
        **selection, "prompt": continue_prompt,
    })
    assert continued["data"]["message"]["id"] == second
    assert continued["data"]["message"]["content"] == "The light moved. The light moved."

    plain = await call(api, "POST", path, token=token, status=201, key="no-prompt", data={"message": message})
    replay = await call(api, "POST", path, token=token, status=201, key="no-prompt", data={
        "message": {**message, "prompt": None},
    })
    assert replay["metadata"]["idempotency_replay"] and replay["data"] == plain["data"]
    request_prompts = (send_prompt, regenerate_prompt, continue_prompt)
    for index, messages in enumerate(calls):
        system = messages[0]["content"]
        assert system.startswith("Safe mode is enabled.") and system.endswith("You are Lina.")
        for prompt_index, prompt in enumerate(request_prompts):
            assert (prompt in system) == (index == prompt_index)
            assert all(prompt not in entry["content"] for entry in messages[1:])
        if index < len(request_prompts):
            assert system.index(request_prompts[index]) < system.index(account_prompt)
    assert calls[2][0]["content"].index("Output only the new text") < calls[2][0]["content"].index(continue_prompt)
    assert (await call(api, "GET", "/users/me", token=token))["data"]["user"]["prompt"] == account_prompt


async def test_generation_replay_failure_and_retry_after_bot_deletion(api, monkeypatch):
    calls = []
    long_reply = "The map is in my bag. " * 3500

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        if len(calls) == 2:
            raise provider_client.ProviderError(code="PROVIDER_TIMEOUT")
        if len(calls) == 3:
            raise provider_client.ProviderError(code="PROVIDER_EMPTY_RESPONSE")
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
    ghost = error["data"]["assistant_message"]
    assert ghost["variant_group_id"] is None
    error_path = f"{path}/{ghost['id']}"
    stored_error = await call(api, "GET", error_path, token=access)
    assert stored_error["data"]["message"]["error_code"] == "403"
    updated = (await call(api, "POST", error_path + "/regenerate", status=502, token=access,
                          data=selection, key="failed-again"))["data"]["assistant_message"]
    assert updated["id"] == ghost["id"]
    assert updated["error_code"] != ghost["error_code"] and updated["content"] != ghost["content"]
    visible = (await call(api, "GET", path, token=access))["data"]["messages"]
    assert [item["id"] for item in visible][-2:] == [first_id, ghost["id"]]
    assert (await call(api, "POST", regen, status=409, token=access, data=selection, key="failed"))["code"] == "398"

    retry = await call(api, "POST", error_path + "/regenerate", status=201, token=access, data=selection, key="retry")
    assert retry["metadata"]["removed_generation_error_id"] == ghost["id"]
    assert retry["data"]["assistant_message"]["content"] == long_reply
    assert retry["data"]["assistant_message"]["position"] == first_id
    await call(api, "GET", error_path, token=access, status=404)
    replay = await call(api, "POST", error_path + "/regenerate", status=201, token=access, data=selection, key="retry")
    assert replay["metadata"]["removed_generation_error_id"] == ghost["id"]
    assert replay["data"] == retry["data"]
    versions = await call(api, "GET", f"/conversations/{conversation}/message-versions", token=access)
    assert [entry["id"] for entry in versions["data"]["messages"]] == [first_id]
    assert all("GENERATION ERROR" not in item["content"] for item in calls[-1])


async def test_failed_sends_reuse_one_error_at_the_end_of_the_chat(api, monkeypatch):
    results = iter(("PROVIDER_TIMEOUT", "PROVIDER_EMPTY_RESPONSE", None, "PROVIDER_TIMEOUT", None))

    async def generate(provider, model, messages, options, **kwargs):
        assert all("GENERATION ERROR" not in item["content"] for item in messages)
        failure = next(results)
        if failure is not None:
            raise provider_client.ProviderError(code=failure)
        return "Here is your reply."

    monkeypatch.setattr(provider_client, "generate", generate)
    access, _, conversation, selection = await setup_chat(api)
    path = f"/conversations/{conversation}/messages"

    async def send(content, status):
        return await call(api, "POST", path, status=status, token=access, data={
            "message": {**selection, "content": content},
        })

    first = (await send("First message.", 502))["data"]
    second = (await send("Second message.", 502))["data"]
    first_error, second_error = first["assistant_message"], second["assistant_message"]
    assert first_error["id"] == second_error["id"]
    assert first_error["error_code"] != second_error["error_code"]
    assert second_error["variant_group_id"] is None
    assert second_error["reply_to_id"] == second["user_message"]["id"]
    messages = (await call(api, "GET", path, token=access))["data"]["messages"]
    assert [item["id"] for item in messages[1:]] == [
        first["user_message"]["id"], second["user_message"]["id"], first_error["id"],
    ]

    success = await send("Third message.", 201)
    assert success["metadata"]["removed_generation_error_id"] == first_error["id"]
    messages = (await call(api, "GET", path, token=access))["data"]["messages"]
    assert all(item["kind"] != "generation_error" for item in messages)
    fourth = (await send("Fourth message.", 502))["data"]
    new_error = fourth["assistant_message"]["id"]
    recovered = await call(api, "POST", f"{path}/{new_error}/regenerate", status=201, token=access, data=selection)
    assert recovered["metadata"]["removed_generation_error_id"] == new_error
    recovered_reply = recovered["data"]["assistant_message"]
    assert recovered_reply["variant_group_id"] == recovered_reply["id"]
    assert recovered_reply["reply_to_id"] == fourth["user_message"]["id"]
    messages = (await call(api, "GET", path, token=access))["data"]["messages"]
    assert messages[-1] == recovered_reply and all(item["kind"] != "generation_error" for item in messages)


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


async def test_account_rules_merge_reset_and_apply_to_existing_dialogues(api, monkeypatch):
    calls = []

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages[0]["content"])
        return "The light moved."

    monkeypatch.setattr(provider_client, "generate", generate)
    token, _, conversation, selection = await setup_chat(api)
    profile = (await call(api, "GET", "/users/me", token=token))["data"]["user"]
    assert profile["prompt_rules_version"] == 1
    assert profile["prompt_rules_default"] is True
    assert profile["prompt_rule_overrides"] == {}
    assert profile["prompt_rules"] == dict.fromkeys(PROMPT_RULES, True)

    async def patch(data, status=200):
        return (await call(api, "PATCH", "/users/me", token=token, data=data, status=status))["data"].get("user")

    for data in (
        {"prompt_rules_default": "false"},
        {"prompt_rules_default": None},
        {"prompt_rule_overrides": None},
        {"prompt_rule_overrides": {"short_replies": 1}},
        {"prompt_rule_overrides": {"unknown": False}},
    ):
        await patch(data, 422)
    await patch({"prompt_rule_overrides": {"short_replies": False}})
    profile = await patch({"prompt_rule_overrides": {"scene_continuity": False}, "prompt": "Describe light."})
    assert profile["prompt_rule_overrides"] == {"short_replies": False, "scene_continuity": False}
    assert profile["prompt_rules"]["short_replies"] is False
    assert profile["prompt_rules"]["advance_scene"] is True
    assert (await call(api, "GET", f"/users/{profile['id']}", token=token))["data"]["user"] == profile

    path = f"/conversations/{conversation}/messages"
    await call(api, "POST", path, status=201, token=token, data={"message": {**selection, "content": "Look."}})
    assert PROMPT_RULES["short_replies"] not in calls[-1]
    assert PROMPT_RULES["scene_continuity"] not in calls[-1]
    assert PROMPT_RULES["advance_scene"] in calls[-1]
    assert "above style and character" in calls[-1]
    assert "Describe light." in calls[-1]

    profile = await patch({"prompt_rule_overrides": {"scene_continuity": None}})
    assert profile["prompt_rule_overrides"] == {"short_replies": False}
    assert profile["prompt_rules"]["scene_continuity"] is True
    profile = await patch({"prompt_rules_default": False, "prompt_rule_overrides": {"short_replies": True}})
    assert profile["prompt_rule_overrides"] == {"short_replies": True}
    assert [name for name, enabled in profile["prompt_rules"].items() if enabled] == ["short_replies"]
    profile = await patch({"prompt_rules_default": True})
    assert profile["prompt_rule_overrides"] == {}
    assert all(profile["prompt_rules"].values())
    assert profile["prompt"] == "Describe light."


async def test_continue_selected_variant_replay_and_regenerate(api, monkeypatch):
    calls = []
    answers = iter(("An older answer.", "The character waits.", "  An owl calls.", "\n\nIt listens.", "Another answer."))

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        return next(answers)

    monkeypatch.setattr(provider_client, "generate", generate)
    token, _, conversation, selection = await setup_chat(api)
    path = f"/conversations/{conversation}/messages"
    sent = (await call(api, "POST", path, status=201, token=token, key="send", data={
        "message": {**selection, "content": "What happens next?"},
    }))["data"]
    original = sent["assistant_message"]
    regen_options = {**selection, "max_output_tokens": 40}
    regenerated = (await call(api, "POST", f"{path}/{original['id']}/regenerate", status=201, token=token,
                              key="regenerate", data=regen_options))["data"]["assistant_message"]
    target_path = f"{path}/{regenerated['id']}"
    await call(api, "POST", f"{path}/{original['id']}/activate", token=token)
    assert (await call(api, "POST", target_path + "/continue", token=token, data=selection,
                       status=409))["code"] == "432"
    await call(api, "POST", target_path + "/activate", token=token)
    # Activating a reply after the original generation can move its live timestamp.
    async with api._transport.app.state.session_factory.begin() as session:
        selected = await session.get(Message, regenerated["id"])
        selected.updated_at = regenerated["updated_at"] + 1
    assert (await call(api, "POST", target_path + "/continue", token=token, data=regen_options,
                       key="regenerate", status=409))["code"] == "250"
    first = await call(api, "POST", target_path + "/continue", token=token, data=selection, key="continue-1")
    first_message = first["data"]["message"]
    assert first_message["content"] == "The character waits. An owl calls."
    for field in ("id", "position", "variant_group_id", "reply_to_id", "added_at"):
        assert first_message[field] == regenerated[field]
    assert calls[-1][-2:] == [
        {"role": "assistant", "content": "The character waits."},
        {"role": "user", "content": generation_service.CONTINUATION_TURN},
    ]
    assert "What happens next?" in [item["content"] for item in calls[-1]]
    assert "An older answer." not in [item["content"] for item in calls[-1]]
    assert "20–35 new words" in calls[-1][0]["content"]
    assert "Output only the new text" in calls[-1][0]["content"]
    assert (await call(api, "POST", target_path + "/regenerate", token=token, data=selection,
                       key="continue-1", status=409))["code"] == "250"

    await call(api, "PATCH", "/users/me", token=token, data={"prompt_rule_overrides": {"short_replies": False}})
    second = await call(api, "POST", target_path + "/continue", token=token, data=selection, key="continue-2")
    second_message = second["data"]["message"]
    assert second_message["content"] == first_message["content"] + "\n\nIt listens."
    assert calls[-1][-2]["content"] == first_message["content"]
    assert "20–35" not in calls[-1][0]["content"]
    replay = await call(api, "POST", target_path + "/continue", token=token, data=selection, key="continue-1")
    assert replay["metadata"]["idempotency_replay"] is True
    assert replay["data"] == first["data"]
    messages = (await call(api, "GET", path, token=token))["data"]["messages"]
    assert [item["kind"] for item in messages] == ["greeting", "text", "text"]
    assert messages[-1] == second_message
    third = await call(api, "POST", target_path + "/regenerate", token=token, data=selection, status=201)
    assert third["data"]["assistant_message"]["position"] == regenerated["position"]
    variants = (await call(api, "GET", target_path + "/variants", token=token))["data"]
    assert any(item["content"] == second_message["content"] for item in variants["alternatives"])
    assert "Output only the new text" not in calls[-1][0]["content"]
    assert len(calls) == 5

    old_replay = await call(api, "POST", f"{path}/{original['id']}/regenerate", status=201, token=token,
                            key="regenerate", data=regen_options)
    assert old_replay["data"]["assistant_message"] == regenerated
    await call(api, "DELETE", target_path, token=token)
    assert (await call(api, "POST", target_path + "/continue", token=token, data=selection,
                       key="continue-1", status=409))["code"] == "398"
    async with api._transport.app.state.session_factory() as session:
        recorded = await session.scalar(select(GenerationRequest).where(
            GenerationRequest.conversation_id == conversation,
            GenerationRequest.idempotency_key == b"continue-1",
        ))
        assert recorded.response_snapshot is None


async def test_continue_failures_recovery_and_shared_slot(api, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        if len(calls) == 2:
            raise provider_client.ProviderError(code="PROVIDER_TIMEOUT")
        if len(calls) == 3:
            entered.set()
            await release.wait()
        return "The map lies on the table."

    monkeypatch.setattr(provider_client, "generate", generate)
    token, _, conversation, selection = await setup_chat(api)
    other_token, _, _, _ = await setup_chat(api)
    path = f"/conversations/{conversation}/messages"
    sent = (await call(api, "POST", path, status=201, token=token,
                       data={"message": {**selection, "content": "Where is the map?"}}))["data"]
    original = sent["assistant_message"]
    target = f"{path}/{original['id']}/continue"
    before = (await call(api, "GET", path, token=token))["data"]
    greeting, user_message, _ = before["messages"]
    assert (await call(api, "POST", target, status=401, data=selection))["code"] == "177"
    assert (await call(api, "POST", target, status=404, token=other_token, data=selection))["code"] == "424"
    assert (await call(api, "POST", f"{path}/{greeting['id']}/continue", status=403, token=token,
                       data=selection))["code"] == "390"
    assert (await call(api, "POST", f"{path}/{user_message['id']}/continue", status=409, token=token,
                       data=selection))["code"] == "431"
    for _ in range(2):
        failed = await call(api, "POST", target, status=502, token=token, data=selection, key="timeout")
        assert failed["code"] == "403" and failed["data"] == {}
    assert failed["metadata"]["idempotency_replay"] is True

    factory = api._transport.app.state.session_factory
    pending = asyncio.create_task(call(api, "POST", target, status=409, token=token, data=selection, key="abandoned"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        blocked = await call(api, "POST", path, status=409, token=token, data={
            "message": {**selection, "content": "Try again."},
        })
        assert blocked["code"] == "384"
        async with factory.begin() as session:
            await session.execute(update(GenerationRequest).where(
                GenerationRequest.conversation_id == conversation,
                GenerationRequest.idempotency_key == b"abandoned",
            ).values(lease_until=unix_now() - 1))
        await generation_service.recover_abandoned(factory)
    finally:
        release.set()
        assert (await pending)["code"] == "397"
    recovered = await call(api, "POST", target, status=502, token=token, data=selection, key="abandoned")
    assert recovered["code"] == "419" and recovered["data"] == {}
    assert recovered["metadata"]["idempotency_replay"] is True
    assert (await call(api, "GET", path, token=token))["data"] == before
    assert len(calls) == 3
    await call(api, "POST", path, status=201, token=token,
               data={"message": {**selection, "content": "What else?"}})
    assert (await call(api, "POST", target, status=409, token=token, data=selection))["code"] == "433"


async def test_continue_memory_budget_and_size_limit_are_atomic(api, monkeypatch):
    calls = []
    answer = "A bird sings."

    async def generate(provider, model, messages, options, **kwargs):
        calls.append(messages)
        if messages[0]["content"].startswith("Summarize"):
            return ""
        return answer

    monkeypatch.setattr(provider_client, "generate", generate)
    token, _, conversation, selection = await setup_chat(api)
    path = f"/conversations/{conversation}"
    messages_path = path + "/messages"
    sent = (await call(api, "POST", messages_path, status=201, token=token, data={
        "message": {**selection, "content": "x" * 190},
    }))["data"]
    original = sent["assistant_message"]
    target = f"{messages_path}/{original['id']}/continue"
    async with api._transport.app.state.session_factory.begin() as session:
        saved = await session.get(Conversation, conversation)
        saved.memory = "Stale memory of the reply"
        saved.memory_through_id = original["position"]
    monkeypatch.setattr(generation_service, "MAX_MESSAGE_BYTES", 30)
    answer = "é" * 9
    too_large = await call(api, "POST", target, status=422, token=token, data=selection, key="oversize")
    assert too_large["code"] == "434"
    assert (await call(api, "GET", path, token=token))["data"]["conversation"]["memory"] == "Stale memory of the reply"
    assert (await call(api, "GET", f"{messages_path}/{original['id']}", token=token))["data"]["message"] == original
    answer = "é" * 8
    continued = (await call(api, "POST", target, token=token, data=selection))["data"]["message"]
    assert continued["content"] == original["content"] + " " + answer
    assert (await call(api, "GET", path, token=token))["data"]["conversation"]["memory"] == ""
    summaries = [messages for messages in calls if messages[0]["content"].startswith("Summarize")]
    assert summaries
    assert all("Output only the new text" not in str(messages) and original["content"] not in str(messages)
               and generation_service.CONTINUATION_TURN not in str(messages) for messages in summaries)
    assert calls[-1][-2]["content"] == original["content"]
    assert calls[-1][-1]["content"] == generation_service.CONTINUATION_TURN
    assert "Stale memory of the reply" not in str(calls[-1])

    await call(api, "PATCH", f"{messages_path}/{original['id']}", token=token, data={
        "message": {"content": "x" * 125},
    })
    calls.clear()
    too_much_context = await call(api, "POST", target, status=422, token=token, data=selection)
    assert too_much_context["code"] == "395"
    assert calls == []

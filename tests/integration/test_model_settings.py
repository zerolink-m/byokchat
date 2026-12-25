from types import SimpleNamespace

import pytest
from cursedapi.fastapi import CursedAPI
from fastapi import Request
from httpx import ASGITransport, AsyncClient

from byokchat.api.codes import register_application_codes
from byokchat.db.metadata import metadata
from byokchat.db.session import create_database
from byokchat.generation import service, settings
from byokchat.providers import routes
from byokchat.providers.models import Provider
from byokchat.users.models import User


MODEL = "vendor/chat-v2"
MODELS = "/providers/1/models"
PATCH_MODEL = MODELS + "/settings"
GENERATION = "/admin/settings/generation"
ADMIN = {"x-id": "3"}
CATALOG = {"context_window": 32768, "max_output_tokens": 4096,
           "default_parameters": {"temperature": 0.3, "top_p": 0.9}}
ORIGINAL = {
    MODEL: {"type": "discovered", "available": True, "catalog": CATALOG},
    "local": {"type": "manual", "context_window": 12000, "generation_defaults": {"temperature": 0.7}},
    "remote": {"type": "discovered", "available": False, "catalog": {"name": "Remote", "context_window": 16000}},
}


@pytest.fixture
async def api():
    engine, sessions = create_database("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    async with sessions.begin() as db:
        for uid in (1, 2, 3):
            db.add(User(id=uid, email=f"{uid}@example.test", password="hash", role="admin" if uid == 3 else "user"))
        await db.flush()
        db.add(Provider(id=1, user_id=1, base_url="https://example.test", models=ORIGINAL))

    async def principal(request: Request):
        uid = int(request.headers.get("x-id", 1))
        return SimpleNamespace(id=uid, role="admin" if uid == 3 else "user")

    app = CursedAPI(session_factory=sessions, principal=principal)
    register_application_codes(app)
    routes.register(app)
    settings.register(app)
    try:
        async with AsyncClient(transport=ASGITransport(app=app.app), base_url="http://test") as client:
            yield client, sessions
    finally:
        await engine.dispose()


async def test_patch_one_model_preserves_catalog_and_resets_only_explicit_nulls(api):
    client, sessions = api

    async def patch(changes):
        response = await client.patch(PATCH_MODEL, json={"data": {"model_id": MODEL, "settings": changes}})
        assert response.status_code == 200, response.text
        model = response.json()["data"]["model"]
        assert model["id"] == MODEL
        return model["settings"]

    changes = {"max_output_tokens": 2000, "default_output_tokens": 600, "temperature": 0, "top_p": 0.5}
    result = await patch(changes)
    assert {key: result[key] for key in changes} == changes
    async with sessions() as db:
        provider = await db.get(Provider, 1)
        assert provider.models == ORIGINAL | {MODEL: ORIGINAL[MODEL] | {
            "max_output_tokens": 2000,
            "generation_defaults": {"max_output_tokens": 600, "temperature": 0, "top_p": 0.5},
        }}

    await patch({"max_output_tokens": None, "default_output_tokens": None, "temperature": None})
    async with sessions() as db:
        provider = await db.get(Provider, 1)
        assert provider.models == ORIGINAL | {MODEL: ORIGINAL[MODEL] | {"generation_defaults": {"top_p": 0.5}}}
    response = await client.get(MODELS)
    assert response.status_code == 200, response.text
    model = response.json()["data"]["models"][MODEL]
    assert model["max_output_tokens"] == 4096
    assert model["catalog"] == CATALOG


async def test_model_patch_requires_owner_and_existing_model(api):
    client, sessions = api
    data = {"model_id": MODEL, "settings": {"temperature": 0}}
    assert (await client.patch(PATCH_MODEL, headers={"x-id": "2"}, json={"data": data})).status_code == 404
    missing = data | {"model_id": "vendor/missing"}
    assert (await client.patch(PATCH_MODEL, json={"data": missing})).status_code == 404
    async with sessions() as db:
        assert (await db.get(Provider, 1)).models == ORIGINAL


async def test_generation_settings_are_admin_only(api):
    client, _ = api
    assert (await client.get(GENERATION)).status_code == 403
    assert (await client.patch(GENERATION, json={"data": {"temperature": 0}})).status_code == 403


@pytest.mark.parametrize("method", ["PATCH", "GET"])
async def test_generation_settings_keep_output_ceiling_distinct_from_default(api, method):
    client, _ = api
    changes = {"max_output_tokens": 2048, "default_output_tokens": 512, "temperature": 0}
    response = await client.patch(GENERATION, headers=ADMIN, json={"data": changes})
    assert response.status_code == 200, response.text
    if method == "GET":
        response = await client.get(GENERATION, headers=ADMIN)
        assert response.status_code == 200, response.text
    result = response.json()["data"]["settings"]
    assert {key: result[key] for key in changes} == changes


@pytest.fixture
def resolve(monkeypatch):
    monkeypatch.setattr(service, "tokenizer_for", lambda *_: None)

    def budgets(model, *, incoming=None, snapshot=None, **kwargs):
        provider = Provider(models={MODEL: model}, response_type="chat_completions")
        return service.budgets_and_options(provider, MODEL, incoming, snapshot, **kwargs)

    return budgets


def test_missing_limits_use_builtin_then_service_fallbacks(resolve):
    budget, options = resolve({})
    assert budget.maximum == 6144
    assert options == {"max_output_tokens": 1024, "temperature": 0.8, "top_p": 1.0}
    limits = {"context_window": 12000, "max_input_tokens": 11000, "max_output_tokens": 2000}
    budget, options = resolve({}, fallback_limits=limits, global_defaults={"max_output_tokens": 1500})
    assert budget.maximum == 10500
    assert options["max_output_tokens"] == 1500
    with pytest.raises(service.GenerationError) as error:
        resolve({}, fallback_limits=limits, incoming={"max_output_tokens": 2001})
    assert error.value.code == "OUTPUT_LIMIT_EXCEEDED"


def test_catalog_context_without_input_limit_is_not_capped_by_fallback(resolve):
    budget, options = resolve(ORIGINAL[MODEL], fallback_limits={"max_input_tokens": 8000})
    assert options["max_output_tokens"] == 4096
    assert budget.maximum == 32768 - 4096


@pytest.mark.parametrize("layers, expected", [
    (1, 0.3), (2, 0.4), (3, 0.5), (4, 0.6), (5, 0),
])
def test_sampling_priority_from_catalog_through_request(resolve, layers, expected):
    catalog_defaults = CATALOG["default_parameters"] | {"max_output_tokens": 100}
    model = {"catalog": CATALOG | {"default_parameters": catalog_defaults}}
    if layers >= 3:
        model["generation_defaults"] = {"temperature": 0.5, "max_output_tokens": 300}
    _, options = resolve(
        model,
        global_defaults={"temperature": 0.4, "max_output_tokens": 200} if layers >= 2 else {},
        snapshot={"temperature": 0.6, "max_output_tokens": 400} if layers >= 4 else {},
        incoming={"temperature": 0, "max_output_tokens": 500} if layers >= 5 else {},
    )
    assert options["temperature"] == expected
    assert options["max_output_tokens"] == layers * 100
    assert options["top_p"] == 0.9

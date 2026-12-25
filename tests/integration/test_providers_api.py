from types import SimpleNamespace

import httpx
from cursedapi.fastapi import CursedAPI
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.api.codes import register_application_codes
from byokchat.db.base import Base
from byokchat.providers import routes, service
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings
from byokchat.users.models import User


async def test_provider_crud_is_owner_scoped_and_manual_models_survive_refresh(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: Base.metadata.create_all(db, tables=[User.__table__, Provider.__table__, ServiceSettings.__table__]),
            )
        async with sessions.begin() as db:
            db.add_all([
                User(id=1, email="owner@example.com", password="test"),
                User(id=2, email="other@example.com", password="test"),
            ])

        async def principal(request: Request):
            return SimpleNamespace(id=int(request.headers["x-user"]), role="user")

        async def validate_endpoint(value, **kwargs):
            assert not kwargs["allow_private"]
            return value

        discovered = {"existing": {"context_window": 4096}, "remote": {
            "context_window": 12000, "max_output_tokens": 3000, "supported_parameters": ["max_tokens"],
        }}

        async def discover(*args, **kwargs):
            if discovered is None:
                raise routes.ProviderError("Unavailable")
            return discovered

        monkeypatch.setattr(routes, "validate_url", validate_endpoint)
        monkeypatch.setattr(routes, "discover_models", discover)
        api = CursedAPI(spec_version="1.2", principal=principal, session_factory=sessions)
        register_application_codes(api)
        api.app.state.settings = SimpleNamespace(provider_timeout_seconds=2)
        routes.register(api)
        app = FastAPI()
        app.mount("/v1", api.app)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-user": "1"},
        ) as client:
            response = await client.post("/v1/providers", json={
                "data": {"provider": {
                    "base_url": "https://example.com/service/v1",
                    "auth_key": "private-key",
                    "models": {"existing": {"context_window": 8192}},
                }},
            })
            assert response.status_code == 201, response.text
            provider = response.json()["data"]["provider"]
            assert provider["auth_key"] == "private-key"
            assert provider["models"]["existing"]["type"] == "manual"
            assert provider["models"]["remote"]["type"] == "discovered"
            assert provider["models"]["remote"]["max_input_tokens"] == 12000
            assert provider["models"]["remote"]["max_output_tokens"] == 3000
            assert provider["models"]["remote"]["output_limit_parameter"] == "max_tokens"
            path = f"/v1/providers/{provider['id']}"
            assert (await client.get(path, headers={"x-user": "2"})).status_code == 404
            assert (await client.get(path + "/models", headers={"x-user": "2"})).status_code == 404
            assert (await client.get(path + "/models")).status_code == 200

            discovered = {"existing": {}}
            response = await client.post(path + "/models/refresh")
            assert response.status_code == 200, response.text
            models = response.json()["data"]["models"]
            assert models["existing"]["type"] == "manual"
            assert models["existing"]["context_window"] == 8192
            assert models["remote"]["available"] is False

            patch = await client.patch(path, json={"data": {"provider": {"models": {
                "existing": {"context_window": 8192},
                "remote": {"type": "discovered", "max_output_tokens": 512},
            }}}})
            assert patch.status_code == 200, patch.text
            assert patch.json()["data"]["provider"]["models"]["remote"]["catalog"]["max_output_tokens"] == 3000
            discovered = {"existing": {}, "remote": {"context_window": 14000, "max_output_tokens": 5000}}
            refreshed = await client.post(path + "/models/refresh")
            assert refreshed.status_code == 200, refreshed.text
            remote = refreshed.json()["data"]["models"]["remote"]
            assert remote["context_window"] == 14000 and remote["max_output_tokens"] == 512
            assert remote["catalog"]["max_output_tokens"] == 5000

            discovered = None
            failed = await client.post(path + "/models/refresh")
            assert failed.status_code == 502 and failed.json()["code"] == "418"
            response = await client.post("/v1/providers", json={
                "data": {"provider": {
                    "base_url": "https://example.com/no-catalog/v1", "models": {"manual": {}},
                }},
            })
            assert response.status_code == 201, response.text
            provider = response.json()["data"]["provider"]
            assert provider["models"]["manual"]["type"] == "manual"
            assert provider["models_synced_at"] is None
    finally:
        await engine.dispose()


async def test_scheduled_discovery_uses_owner_role_and_skips_fresh_catalog(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda db: Base.metadata.create_all(db, tables=[User.__table__, Provider.__table__, ServiceSettings.__table__]),
            )
        async with sessions.begin() as db:
            db.add(User(id=1, email="owner@example.com", password="test", role="admin"))
            db.add(Provider(
                id=1, user_id=1, base_url="http://127.0.0.1/v1", added_at=1,
                models={"manual": {"type": "manual", "max_output_tokens": 100}},
            ))

        calls = []

        async def discover(target, *, allow_private, timeout):
            calls.append((target.id, allow_private))
            return {"manual": {}, "new": {}}

        monkeypatch.setattr(service, "discover_models", discover)
        await service.refresh_catalogs(sessions, interval_seconds=3600)
        await service.refresh_catalogs(sessions, interval_seconds=3600)
        assert calls == [(1, True)]
        async with sessions() as db:
            provider = await db.get(Provider, 1)
            assert provider.models["manual"] == {"type": "manual", "max_output_tokens": 100}
            assert provider.models["new"] == {"type": "discovered", "available": True}
    finally:
        await engine.dispose()

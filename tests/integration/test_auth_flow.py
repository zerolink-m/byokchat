import jwt
import pytest
from cursedapi.fastapi import CursedAPI
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from byokchat.api.codes import register_application_codes
from byokchat.auth.routes import principal, register
from byokchat.db.base import unix_now
from byokchat.sessions.models import Session
from byokchat.sessions.service import cleanup_sessions, inactivity_cutoff
from byokchat.settings import Settings
from byokchat.users.models import User


SECRET = "test-secret-with-at-least-32-bytes"
PASSWORD = "initial test password"


@pytest.fixture
async def auth_api():
    engine = create_async_engine("sqlite+aiosqlite://")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as db:
        await db.run_sync(User.__table__.create)
        await db.run_sync(Session.__table__.create)

    api = CursedAPI(spec_version="1.2", principal=principal, session_factory=factory)
    register_application_codes(api)
    api.app.state.settings = Settings(
        database_url="mysql+asyncmy://dbuser:dbpass@localhost/byokchat", jwt_secret=SECRET,
    )
    api.app.state.session_factory = factory
    register(api)
    app = FastAPI()
    app.mount("/v1", api.app)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers={"User-Agent": ""},
    ) as client:
        yield client, factory
    await engine.dispose()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def payload(email, password=PASSWORD):
    return {"data": {"email": email, "password": password}}


async def sign_up(client, email="reader@example.com"):
    result = await client.post("/v1/auth/register", json=payload(email))
    assert result.status_code == 201, result.text
    assert set(result.json()["data"]) == {"refresh_token"}
    return result.json()["data"]["refresh_token"]


async def as_access(client, refresh):
    result = await client.post("/v1/auth/refresh", headers=bearer(refresh))
    assert result.status_code == 200, result.text
    assert set(result.json()["data"]) == {"access_token"}
    return result.json()["data"]["access_token"]


async def test_register_refresh_records_session_and_revoke_denies_both_tokens(auth_api):
    client, _ = auth_api
    assert (await client.get("/v1/users/me")).status_code == 401
    refresh = await sign_up(client)
    duplicate = await client.post("/v1/auth/register", json=payload("reader@example.com"))
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "414"
    assert (await client.get("/v1/users/me", headers=bearer(refresh))).status_code == 401

    response = await client.post("/v1/auth/refresh", headers={
        **bearer(refresh), "Time-Zone": "Europe/Moscow", "User-Agent": "custom",
        "Accept-Language": "ru-RU",
    })
    assert response.status_code == 200, response.text
    access = response.json()["data"]["access_token"]
    assert (await client.post("/v1/auth/refresh", headers=bearer(access))).status_code == 401
    users_me = await client.get("/v1/users/me", headers=bearer(access))
    assert users_me.json()["data"]["user"]["email"] == "reader@example.com"
    assert "password" not in users_me.json()["data"]["user"]

    session_id = jwt.decode(refresh, SECRET, algorithms=["HS256"])["session_id"]
    session_url = f"/v1/sessions/{session_id}"
    first = await client.get(f"{session_url}?expand=user", headers=bearer(access))
    assert first.status_code == 200, first.text
    data = first.json()["data"]["session"]
    assert (data["time_zone"], data["language"], data["user_agent"]) == (
        "Europe/Moscow", "ru-RU", "custom",
    )
    assert data["ip"] == "127.0.0.1"
    assert data["user"]["email"] == "reader@example.com"

    access = await as_access(client, refresh)
    second = await client.get(session_url, headers=bearer(access))
    assert second.json()["data"]["session"]["time_zone"] is None
    assert second.json()["data"]["session"]["language"] is None
    assert second.json()["data"]["session"]["user_agent"] is None
    assert (await client.delete(session_url, headers=bearer(access))).status_code == 200
    assert (await client.get("/v1/users/me", headers=bearer(access))).status_code == 401
    revoked = await client.post("/v1/auth/refresh", headers=bearer(refresh))
    assert revoked.status_code == 401 and revoked.json()["code"] == "415"


async def test_session_scope_and_expired_session_cleanup(auth_api):
    client, factory = auth_api
    first_refresh = await sign_up(client)
    other_refresh = await sign_up(client, "other@example.com")
    first_access = await as_access(client, first_refresh)
    other_id = jwt.decode(other_refresh, SECRET, algorithms=["HS256"])["session_id"]

    assert (await client.get(f"/v1/sessions/{other_id}", headers=bearer(first_access))).status_code == 404
    assert (await client.delete(f"/v1/sessions/{other_id}", headers=bearer(first_access))).status_code == 404
    assert (await client.get("/v1/users", headers=bearer(first_access))).status_code == 403

    async with factory.begin() as db:
        await db.execute(update(Session).where(Session.id == other_id).values(
            last_login=inactivity_cutoff(unix_now(), 60),
        ))
    response = await client.post("/v1/auth/refresh", headers=bearer(other_refresh))
    assert response.status_code == 401
    assert response.json()["code"] == "416"
    assert await cleanup_sessions(factory) == 1


async def test_password_change_requires_old_password_and_keeps_current_session(auth_api):
    client, _ = auth_api
    email = "reader@example.com"
    refresh = await sign_up(client, email)
    access = await as_access(client, refresh)
    logged_in = await client.post("/v1/auth/login", json=payload(email))
    assert logged_in.status_code == 200
    other = logged_in.json()["data"]
    assert set(other) == {"access_token", "refresh_token"}
    new_password = "a different password"

    wrong = await client.patch("/v1/auth/password", headers=bearer(access), json={
        "data": {"old_password": "incorrect", "new_password": new_password},
    })
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "413"
    changed = await client.patch("/v1/auth/password", headers=bearer(access), json={
        "data": {"old_password": PASSWORD, "new_password": new_password},
    })
    assert changed.status_code == 200
    assert (await client.get("/v1/users/me", headers=bearer(access))).status_code == 200
    assert (await client.get("/v1/users/me", headers=bearer(other["access_token"]))).status_code == 401
    invalid = await client.post("/v1/auth/login", json=payload(email))
    assert invalid.status_code == 401 and invalid.json()["code"] == "412"
    assert (await client.post("/v1/auth/login", json=payload(email, new_password))).status_code == 200


async def test_admin_user_crud_hashes_password_and_does_not_disclose_it(auth_api):
    client, factory = auth_api
    refresh = await sign_up(client)
    access = await as_access(client, refresh)
    admin_id = jwt.decode(access, SECRET, algorithms=["HS256"])["user_id"]
    async with factory.begin() as db:
        await db.execute(update(User).where(User.id == admin_id).values(role="admin"))

    created = await client.post("/v1/users", headers=bearer(access), json={
        "data": {"user": {"email": "created@example.com", "password": PASSWORD}},
    })
    assert created.status_code == 201, created.text
    user = created.json()["data"]["user"]
    assert "password" not in user
    async with factory() as db:
        assert (await db.get(User, user["id"])).password.startswith("$argon2id$")
    result = await client.get("/v1/users", headers=bearer(access), params={
        "search": "created", "search_column": "email", "search_method": "include",
    })
    assert result.status_code == 200, result.text
    assert result.json()["data"]["settings"]["total"] == 1

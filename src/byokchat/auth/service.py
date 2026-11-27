from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import delete, select

from byokchat.auth.passwords import hash_password, verify_password
from byokchat.auth.tokens import AuthFailure, decode_token, encode_token, extract_bearer
from byokchat.db.base import unix_now
from byokchat.sessions.models import Session
from byokchat.sessions.service import inactivity_cutoff, refresh_session, session_metadata
from byokchat.users.models import User


@dataclass(frozen=True)
class Identity:
    id: int
    session_id: int
    role: str

    @property
    def user_id(self) -> int:
        return self.id

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


async def _open_session(db, request: Request, user_id: int) -> tuple[Session, int]:
    now = unix_now()
    row = Session(user_id=user_id, last_login=now, **session_metadata(request))
    db.add(row)
    await db.flush()
    return row, now


def _token(request: Request, token_type, row: Session, now: int) -> str:
    settings = request.app.state.settings
    return encode_token(settings.jwt_secret, token_type, row.id, row.user_id, now, settings.access_ttl)


async def register_user(request: Request, email: str, password: str) -> dict:
    prepared = await hash_password(password)
    async with request.app.state.session_factory.begin() as db:
        user = User(email=email, password=prepared)
        db.add(user)
        await db.flush()
        row, now = await _open_session(db, request, user.id)
        return {"refresh_token": _token(request, "refresh", row, now)}


async def login_user(request: Request, email: str, password: str) -> dict:
    factory = request.app.state.session_factory
    async with factory() as db:
        account = (await db.execute(select(User.id, User.password).where(User.email == email))).one_or_none()
    if not await verify_password(password, account.password if account else None):
        raise AuthFailure(message="Invalid email or password.")

    async with factory.begin() as db:
        current = await db.scalar(select(User).where(User.id == account.id).with_for_update())
        if current is None or current.password != account.password:
            raise AuthFailure(message="Invalid email or password.")
        row, now = await _open_session(db, request, current.id)
        return {
            "access_token": _token(request, "access", row, now),
            "refresh_token": _token(request, "refresh", row, now),
        }


async def refresh_access(request: Request) -> dict:
    settings = request.app.state.settings
    claims = decode_token(extract_bearer(request.headers), settings.jwt_secret, "refresh")
    async with request.app.state.session_factory.begin() as db:
        row = await db.scalar(select(Session).where(
            Session.id == claims.session_id, Session.user_id == claims.user_id,
        ).with_for_update())
        if row is None:
            raise AuthFailure()
        now = unix_now()
        if row.last_login <= inactivity_cutoff(now, settings.session_idle_days):
            raise AuthFailure("TOKEN_EXPIRED")
        refresh_session(row, request, now)
        return {"access_token": _token(request, "access", row, now)}


async def authenticate_access(request: Request) -> Identity:
    settings = request.app.state.settings
    claims = decode_token(extract_bearer(request.headers), settings.jwt_secret, "access")
    async with request.app.state.session_factory() as db:
        account = (await db.execute(
            select(Session.last_login, User.role).join(User, User.id == Session.user_id).where(
                Session.id == claims.session_id, Session.user_id == claims.user_id,
            ),
        )).one_or_none()
    if account is None:
        raise AuthFailure()
    if account.last_login <= inactivity_cutoff(unix_now(), settings.session_idle_days):
        raise AuthFailure("TOKEN_EXPIRED")
    return Identity(claims.user_id, claims.session_id, account.role)


async def change_password(
    request: Request, identity: Identity, old_password: str, new_password: str,
) -> None:
    factory = request.app.state.session_factory
    async with factory() as db:
        previous_hash = await db.scalar(select(User.password).where(User.id == identity.id))
    if not await verify_password(old_password, previous_hash):
        raise AuthFailure(message="Incorrect current password.")
    prepared = await hash_password(new_password)
    async with factory.begin() as db:
        user = await db.scalar(select(User).where(User.id == identity.id).with_for_update())
        if user is None or user.password != previous_hash:
            raise AuthFailure(message="Incorrect current password.")
        user.password = prepared
        user.updated_at = unix_now()
        await db.execute(delete(Session).where(
            Session.user_id == identity.id, Session.id != identity.session_id,
        ))

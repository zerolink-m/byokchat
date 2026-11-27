from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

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
        try:
            await db.flush()
        except IntegrityError as exc:
            raise AuthFailure("ACCOUNT_EMAIL_TAKEN") from exc
        row, now = await _open_session(db, request, user.id)
        return {"refresh_token": _token(request, "refresh", row, now)}


async def login_user(request: Request, email: str, password: str) -> dict:
    factory = request.app.state.session_factory
    async with factory() as db:
        account = (await db.execute(select(User.id, User.password).where(User.email == email))).one_or_none()
    if not await verify_password(password, account.password if account else None):
        raise AuthFailure("LOGIN_CREDENTIALS_INVALID")

    async with factory.begin() as db:
        current = await db.scalar(select(User).where(User.id == account.id).with_for_update())
        if current is None or current.password != account.password:
            raise AuthFailure("LOGIN_CREDENTIALS_INVALID")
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
            raise AuthFailure("SESSION_INVALIDATED")
        now = unix_now()
        if row.last_login <= inactivity_cutoff(now, settings.session_idle_days):
            raise AuthFailure("SESSION_IDLE_EXPIRED")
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
        raise AuthFailure("SESSION_INVALIDATED")
    if account.last_login <= inactivity_cutoff(unix_now(), settings.session_idle_days):
        raise AuthFailure("SESSION_IDLE_EXPIRED")
    return Identity(claims.user_id, claims.session_id, account.role)


async def change_password(
    request: Request, identity: Identity, old_password: str, new_password: str,
) -> None:
    factory = request.app.state.session_factory
    async with factory() as db:
        previous_hash = await db.scalar(select(User.password).where(User.id == identity.id))
    if not await verify_password(old_password, previous_hash):
        raise AuthFailure("CURRENT_PASSWORD_INCORRECT")
    prepared = await hash_password(new_password)
    async with factory.begin() as db:
        user = await db.scalar(select(User).where(User.id == identity.id).with_for_update())
        if user is None or user.password != previous_hash:
            raise AuthFailure("CURRENT_PASSWORD_INCORRECT")
        user.password = prepared
        user.updated_at = unix_now()
        await db.execute(delete(Session).where(
            Session.user_id == identity.id, Session.id != identity.session_id,
        ))

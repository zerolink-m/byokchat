from ipaddress import ip_address

from fastapi import Request
from sqlalchemy import delete

from byokchat.db.base import unix_now
from byokchat.sessions.models import Session


def inactivity_cutoff(now: int, idle_days: int) -> int:
    return now - idle_days * 24 * 60 * 60


def _header(request: Request, name: str, length: int) -> str | None:
    value = request.headers.get(name, "").strip()
    return value[:length] or None


def session_metadata(request: Request) -> dict:
    try:
        packed = ip_address(request.client.host).packed if request.client is not None else None
    except ValueError:
        packed = None
    return {
        "ip": packed,
        "user_agent": _header(request, "user-agent", 512),
        "time_zone": _header(request, "time-zone", 64) or _header(request, "x-time-zone", 64),
        "language": _header(request, "accept-language", 64),
    }


def refresh_session(session: Session, request: Request, now: int) -> None:
    session.last_login = now
    session.updated_at = now
    for key, value in session_metadata(request).items():
        setattr(session, key, value)


async def cleanup_sessions(session_factory, idle_days: int = 60) -> int:
    cutoff = inactivity_cutoff(unix_now(), idle_days)
    async with session_factory.begin() as db:
        result = await db.execute(delete(Session).where(Session.last_login <= cutoff))
        return result.rowcount

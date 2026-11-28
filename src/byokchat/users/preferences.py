from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from byokchat.users.models import User


async def account_nsfw_mode(session: AsyncSession, user_id: int) -> bool:
    return bool(await session.scalar(select(User.nsfw_mode).where(User.id == user_id)))


async def account_generation_preferences(session: AsyncSession, user_id: int) -> tuple[bool, str | None]:
    row = (await session.execute(select(User.nsfw_mode, User.prompt).where(User.id == user_id))).one_or_none()
    return (row.nsfw_mode, row.prompt) if row else (False, None)

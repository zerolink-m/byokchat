from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from byokchat.users.models import User


async def account_nsfw_mode(session: AsyncSession, user_id: int) -> bool:
    return bool(await session.scalar(select(User.nsfw_mode).where(User.id == user_id)))

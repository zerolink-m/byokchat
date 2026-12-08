from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from byokchat.generation.prompt_rules import effective_prompt_rules
from byokchat.users.models import User


async def account_nsfw_mode(session: AsyncSession, user_id: int) -> bool:
    return bool(await session.scalar(select(User.nsfw_mode).where(User.id == user_id)))


async def account_generation_preferences(
    session: AsyncSession, user_id: int
) -> tuple[bool, str | None, dict[str, bool]]:
    account = await session.get(User, user_id)
    if account is None:
        return False, None, effective_prompt_rules(True, {})
    return account.nsfw_mode, account.prompt, account.prompt_rules

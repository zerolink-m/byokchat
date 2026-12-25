from uuid import uuid4

from sqlalchemy import func, select

from byokchat.bots.models import Bot
from byokchat.conversations.models import Conversation
from byokchat.messages.models import Message
from byokchat.statistics.models import UsageEvent


def record(session, event_type, *, user_id, bot_id, conversation_id=None, message_id=None,
           amount=1, key=None, role=None, operation=None, source=None, reason=None, error_code=None):
    details = {"role": role, "operation": operation, "source": source, "reason": reason, "error_code": error_code}
    event_key = f"{event_type}:{key or uuid4().hex}".encode()
    session.add(UsageEvent(
        event_type=event_type, event_key=event_key,
        user_id=user_id, bot_id=bot_id, conversation_id=conversation_id, message_id=message_id,
        amount=amount, details={k: v for k, v in details.items() if v is not None} or None,
    ))


def chat_event(session, conversation, event_type, **kwargs):
    record(session, event_type, user_id=conversation.user_id, bot_id=conversation.origin_bot_id,
           conversation_id=conversation.id, **kwargs)


def message_change(ctx, message, event_type):
    if message.kind == "text":
        chat_event(ctx.session, ctx.state["history_conversation"], event_type,
                   message_id=message.id, role=message.role, source="current" if message.is_current else "variant",
                   reason="explicit" if event_type == "message_deleted" else None)


async def deleting_chats(session, condition, reason):
    # Hold the same parent locks as message writes before counting the rows the FK will remove.
    chats = (await session.execute(select(
        Conversation.id, Conversation.user_id, Conversation.origin_bot_id,
    ).where(condition).with_for_update())).all()
    if not chats:
        return
    owners = {chat.id: (chat.user_id, chat.origin_bot_id) for chat in chats}
    counts = await session.execute(select(
        Message.conversation_id, Message.role, Message.is_current, func.count(),
    ).join(Conversation).where(condition, Message.kind == "text").group_by(
        Message.conversation_id, Message.role, Message.is_current,
    ))
    for chat_id, role, current, amount in counts:
        user_id, bot_id = owners[chat_id]
        record(session, "message_deleted", user_id=user_id, bot_id=bot_id, conversation_id=chat_id,
               reason=reason, role=role, source="current" if current else "variant", amount=amount)
    for chat in chats:
        record(session, "conversation_deleted", user_id=chat.user_id, bot_id=chat.origin_bot_id,
               conversation_id=chat.id, reason="explicit" if reason == "conversation_deleted" else reason)


async def deleting_account(session, user_id):
    await deleting_chats(session, Conversation.user_id == user_id, "user_deleted")
    for bot_id in await session.scalars(select(Bot.id).where(Bot.user_id == user_id).with_for_update()):
        record(session, "bot_deleted", user_id=user_id, bot_id=bot_id, reason="user_deleted")


def generation_result(session, conversation, row, operation, *, error_code=None, message_id=None):
    attrs = dict(operation=operation, key=row.id, message_id=message_id or row.response_message_id)
    if error_code is not None:
        chat_event(session, conversation, "generation_failed", **attrs, error_code=error_code)
        return
    chat_event(session, conversation, "generation_succeeded", **attrs)
    if operation == "regenerate":
        chat_event(session, conversation, "message_regenerated", **attrs, role="assistant")
    elif operation == "continue":
        chat_event(session, conversation, "message_continued", **attrs, role="assistant")


async def interrupted(session, conversation, row, error_code):
    # GenerationRequest.operation historically stores both send and regenerate as "generation".
    operation = row.operation
    if operation == "generation":
        sent = await session.scalar(select(UsageEvent.id).where(UsageEvent.event_key == f"message_sent:{row.id}".encode()))
        operation = "send" if sent else "regenerate"
    generation_result(session, conversation, row, operation, error_code=error_code)

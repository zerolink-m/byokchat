from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.fastapi import ResponseSpec
from cursedapi.filtering import FilterField
from cursedapi.resources import Relation
from cursedapi.sqlalchemy import SQLAlchemyBackend
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import or_, select, update

from byokchat.api.responses import application_errors, bearer_errors, document_crud_errors
from byokchat.analysis.state import invalidate_analysis
from byokchat.conversations.models import Conversation
from byokchat.conversations.routes import conversation_owner
from byokchat.conversations.schemas import ConversationSummary
from byokchat.db.base import unix_now
from byokchat.generation.models import GenerationRequest
from byokchat.messages.models import Message
from byokchat.messages.schemas import MessageRead, MessageUpdate, MessageVariants
from byokchat.statistics.service import message_change


class MessageBackend(SQLAlchemyBackend):
    async def list(self, session, *, query=None, order=(), **kwargs):
        if not order and query is not None and not query.sort:
            position = Message.position.desc() if query.order_echo == "desc" else Message.position.asc()
            order = (position,)
        return await super().list(session, query=query, order=order, **kwargs)


class MessagePolicy(Policy):
    def __init__(self, *, versions_only=False):
        self.versions_only = versions_only

    def authorize(self, ctx):
        return ctx.principal is not None

    async def scope(self, ctx):
        if self.versions_only:
            return Message.is_current.is_(False), Message.kind == "text"
        if ctx.operation == "list":
            return or_(Message.is_current.is_(True), Message.kind == "generation_error")
        if ctx.operation in {"update", "delete"}:
            await lock_conversation_for_write(ctx)
        return None

    async def authorize_object(self, ctx, message):
        if ctx.operation in {"update", "delete"} and message.kind == "greeting":
            raise CursedError(ctx.codes.GREETING_IMMUTABLE)
        if ctx.operation == "update" and (message.role != "assistant" or message.kind != "text"):
            raise CursedError(ctx.codes.MESSAGE_NOT_EDITABLE)
        return True


def message_id(ctx, parameter):
    try:
        value = TypeAdapter(int).validate_python(ctx.path_params[parameter])
    except ValidationError as exc:
        raise CursedError(ctx.codes.INVALID_REQUEST, "Invalid identifier.") from exc
    if not 0 < value <= 2**64 - 1:
        raise CursedError(ctx.codes.INVALID_REQUEST, "Invalid identifier.")
    return value


async def lock_conversation_for_write(ctx):
    from byokchat.generation.service import ensure_idle

    conversation_id = message_id(ctx, "parent_id")
    # Generation takes the same parent lock before reading or writing messages.
    conversation = await ctx.session.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id, *conversation_owner(ctx.principal))
        .with_for_update()
    )
    if conversation is None:
        raise CursedError(ctx.codes.CHAT_CONVERSATION_NOT_FOUND)
    await ensure_idle(ctx.session, conversation_id)
    ctx.state["history_conversation"] = conversation
    return conversation


async def fetch_variant(ctx, conversation_id):
    selected = await ctx.session.scalar(select(Message).join(Conversation).where(
        Message.id == message_id(ctx, "object_id"), Message.conversation_id == conversation_id,
        *conversation_owner(ctx.principal),
    ))
    if selected is None:
        raise CursedError(ctx.codes.CHAT_MESSAGE_NOT_FOUND)
    if selected.variant_group_id is None:
        raise CursedError(ctx.codes.NO_REPLY_VARIANTS)
    return selected


def variant_members(selected):
    return select(Message).where(
        Message.conversation_id == selected.conversation_id,
        Message.variant_group_id == selected.variant_group_id,
    )


async def invalidate_memory(ctx, message):
    conversation = ctx.state["history_conversation"]
    conversation.updated_at = unix_now()
    if message.is_current and message.kind in ("text", "greeting"):
        await invalidate_analysis(ctx.session, conversation)
    if (
        message.is_current
        and message.kind != "generation_error"
        and conversation.memory_through_id is not None
        and message.position <= conversation.memory_through_id
    ):
        conversation.memory = ""
        conversation.memory_through_id = None


def register(api, conversation_resource):
    def add_resource(path, policy, operations, bulk, **options):
        return api.add_resource(
            f"/conversations/{{parent_id}}/{path}",
            singular="message",
            plural="messages",
            backend=MessageBackend(Message, relations={"conversation"}, columns={"position": Message.position}),
            relations={"conversation": Relation(ConversationSummary)},
            read_schema=MessageRead,
            parent=conversation_resource,
            parent_fk="conversation_id",
            policy=policy,
            operations=operations,
            bulk=bulk,
            selectable_fields=True,
            search_fields={"content"},
            sort_fields={"id", "position", "added_at", "updated_at"},
            filter_fields={
                "id": FilterField(int, {"==", "IN"}),
                "reply_to_id": FilterField(int, {"==", "IN", "IS NULL"}),
                "variant_group_id": FilterField(int, {"==", "IN", "IS NULL"}),
                "role": FilterField(str, {"=="}),
                "kind": FilterField(str, {"=="}),
                "added_at": FilterField(int, {"==", ">=", "<="}),
            },
            **options,
        )

    messages = add_resource(
        "messages",
        MessagePolicy(),
        {"list", "get", "update", "delete"},
        {"get", "update", "delete"},
        update_schema=MessageUpdate,
        partial=True,
    )
    write_errors = ("GENERATION_IN_PROGRESS", "GREETING_IMMUTABLE", "CHAT_CONVERSATION_NOT_FOUND")
    document_crud_errors(api, messages, update=(*write_errors, "MESSAGE_NOT_EDITABLE"), delete=write_errors)
    add_resource(
        "message-versions",
        MessagePolicy(versions_only=True),
        {"list", "get"},
        {"get"},
    )

    @messages.hook("before_delete")
    async def record_deletion(ctx, message):
        message_change(ctx, message, "message_deleted")

    @messages.hook("before_delete")
    async def clear_memory_on_delete(ctx, message):
        await invalidate_memory(ctx, message)
        await ctx.session.execute(update(GenerationRequest).where(
            GenerationRequest.response_message_id == message.id,
            GenerationRequest.response_snapshot.is_not(None),
        ).values(response_snapshot=None))

    @messages.override("update")
    async def edit_message(ctx, message, values):
        if values.get("content", message.content) != message.content:
            message_change(ctx, message, "message_edited")
            await invalidate_memory(ctx, message)
        return await messages.backend.update(ctx.session, message, values)

    variant_errors = {
        **bearer_errors(),
        "invalid_id": ResponseSpec("INVALID_REQUEST", "Invalid conversation or message identifier."),
        **application_errors("CHAT_MESSAGE_NOT_FOUND", "NO_REPLY_VARIANTS"),
    }

    @api.action(
        "GET", "/conversations/{parent_id}/messages/{object_id}/variants",
        resource=messages, summary="Read reply variants",
        responses={
            "variants": ResponseSpec("SUCCESS", "The main reply and its saved alternatives.", MessageVariants),
            **variant_errors,
        },
    )
    async def variants(ctx):
        selected = await fetch_variant(ctx, message_id(ctx, "parent_id"))
        entries = (await ctx.session.scalars(variant_members(selected).order_by(Message.id))).all()
        return ctx.respond("variants", data={
            "main_message": next((item for item in entries if item.is_current), None),
            "alternatives": [item for item in entries if not item.is_current and item.kind == "text"],
        })

    @api.action(
        "POST", "/conversations/{parent_id}/messages/{object_id}/activate",
        resource=messages, transactional=True, summary="Select the main reply variant",
        description="Select a saved assistant reply without calling the provider or moving its place in the chat.",
        responses={
            "activated": ResponseSpec("SUCCESS", "The selected main reply.", MessageRead, response_key="message"),
            **variant_errors,
            **application_errors("GENERATION_IN_PROGRESS", "VARIANT_NOT_SELECTABLE", "CHAT_CONVERSATION_NOT_FOUND"),
        },
    )
    async def activate(ctx):
        conversation = await lock_conversation_for_write(ctx)
        selected = await fetch_variant(ctx, conversation.id)
        if selected.kind != "text":
            raise CursedError(ctx.codes.VARIANT_NOT_SELECTABLE)
        if not selected.is_current:
            previous = await ctx.session.scalar(variant_members(selected).where(Message.is_current.is_(True)))
            if previous is not None:
                previous.is_current = False
            selected.is_current = True
            await invalidate_memory(ctx, selected)
            await ctx.session.flush()
        return ctx.respond("activated", data=selected)

    return messages

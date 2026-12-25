from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.filtering import FilterField
from cursedapi.resources import Relation
from cursedapi.sqlalchemy import SQLAlchemyBackend
from sqlalchemy import select

from byokchat.api.responses import document_crud_errors
from byokchat.bots.models import Bot
from byokchat.bots.routes import visible_bots
from byokchat.bots.schemas import BotSummary
from byokchat.conversations.models import Conversation
from byokchat.conversations.schemas import ConversationCreate, ConversationRead, ConversationUpdate
from byokchat.messages.models import Message
from byokchat.users.preferences import account_nsfw_mode
from byokchat.statistics.service import deleting_chats, chat_event


def conversation_owner(principal):
    if principal.role == "admin":
        return ()
    return (Conversation.user_id == principal.id,)


class ConversationPolicy(Policy):
    def authorize(self, ctx):
        return ctx.principal is not None

    def scope(self, ctx):
        return conversation_owner(ctx.principal)


def register(api):
    resource = api.add_resource(
        "/conversations",
        singular="conversation",
        plural="conversations",
        backend=SQLAlchemyBackend(Conversation, relations={"bot"}),
        relations={"bot": Relation(BotSummary, scope=lambda ctx: visible_bots(ctx.principal))},
        read_schema=ConversationRead,
        create_schema=ConversationCreate,
        update_schema=ConversationUpdate,
        policy=ConversationPolicy(),
        operations={"list", "get", "create", "update", "delete"},
        bulk={"get", "create", "delete"},
        partial=True,
        selectable_fields=True,
        search_fields={"model"},
        sort_fields={"id", "added_at", "updated_at", "model"},
        filter_fields={
            "id": FilterField(int, {"==", "IN"}),
            "bot_id": FilterField(int, {"==", "IN", "IS NULL"}),
            "provider_id": FilterField(int, {"==", "IN", "IS NULL"}),
            "model": FilterField(str, {"==", "CONTAINS"}),
            "updated_at": FilterField(int, {"==", ">=", "<="}),
        },
    )
    document_crud_errors(
        api, resource, update=("ACCOUNT_NSFW_MODE_DISABLED", "GENERATION_IN_PROGRESS"),
        delete=("GENERATION_IN_PROGRESS",),
    )

    @resource.hook("before_create")
    async def from_bot(ctx, values):
        query = select(Bot).where(Bot.id == values["bot_id"])
        visibility = visible_bots(ctx.principal)
        if visibility is not None:
            query = query.where(visibility)
        bot = await ctx.session.scalar(query.with_for_update(read=True))
        if bot is None:
            raise CursedError(ctx.codes.OBJECT_NOT_FOUND, "Bot not found.")
        ctx.state["greeting"] = bot.greeting
        return {
            **values,
            "user_id": ctx.principal.id,
            "origin_bot_id": bot.id,
            "nsfw_mode": await account_nsfw_mode(ctx.session, ctx.principal.id),
            "system_prompt": bot.system_prompt,
            "generation_settings_snapshot": bot.generation_settings,
            "memory": "",
        }

    @resource.hook("after_create")
    async def insert_greeting(ctx, conversation):
        ctx.session.add(Message(
            conversation_id=conversation.id,
            role="assistant",
            kind="greeting",
            content=ctx.state.pop("greeting"),
        ))
        await ctx.session.flush()

    @resource.hook("after_create")
    async def record_creation(ctx, conversation):
        chat_event(ctx.session, conversation, "conversation_created", key=conversation.id)

    @resource.hook("before_delete")
    async def require_idle(ctx, conversation):
        # The CRUD executor already holds the conversation row lock on DELETE.
        from byokchat.generation.service import ensure_idle

        await ensure_idle(ctx.session, conversation.id)

    @resource.hook("before_delete")
    async def record_deletion(ctx, conversation):
        await deleting_chats(ctx.session, Conversation.id == conversation.id, "conversation_deleted")

    @resource.override("update")
    async def update_preference(ctx, conversation, values):
        if not await account_nsfw_mode(ctx.session, conversation.user_id):
            raise CursedError(ctx.codes.ACCOUNT_NSFW_MODE_DISABLED)
        await require_idle(ctx, conversation)
        return await resource.backend.update(ctx.session, conversation, values)

    return resource

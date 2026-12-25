from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.fastapi import ResponseSpec
from cursedapi.filtering import FilterField
from cursedapi.sqlalchemy import SQLAlchemyBackend
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import or_
from starlette.responses import Response

from byokchat.api.responses import application_errors, bearer_errors, document_crud_errors
from byokchat.bots.avatar import AVATAR_TYPES, AvatarUnavailable, fetch_avatar
from byokchat.bots.models import Bot
from byokchat.bots.schemas import BotCreate, BotRead, BotUpdate
from byokchat.outbound.urls import OutboundURLError, normalize_url
from byokchat.statistics.service import record


def visible_bots(principal):
    if principal.role == "admin":
        return None
    return or_(Bot.user_id == principal.id, Bot.visibility == "public")


class BotPolicy(Policy):
    def authorize(self, ctx):
        return ctx.principal is not None

    def scope(self, ctx):
        if ctx.principal.role == "admin":
            return None
        if ctx.operation in {"update", "delete"}:
            return Bot.user_id == ctx.principal.id
        return visible_bots(ctx.principal)

    def read_fields(self, ctx, bot):
        if ctx.principal.role == "admin" or bot.user_id == ctx.principal.id:
            return None
        return set(BotRead.model_fields) - {"avatar_source_url"}


def _prepare_values(ctx, values):
    if values.get("avatar_url") is not None:
        try:
            values["avatar_url"] = normalize_url(values["avatar_url"])
            if len(values["avatar_url"]) > 2048:
                raise OutboundURLError("Avatar URL is too long.")
        except OutboundURLError as exc:
            raise CursedError(ctx.codes.AVATAR_URL_INVALID) from exc
    if values.get("generation_settings") is not None:
        values["generation_settings"] = {
            key: value for key, value in values["generation_settings"].items() if value is not None
        }
    return values


def register(api):
    resource = api.add_resource(
        "/bots",
        singular="bot",
        plural="bots",
        backend=SQLAlchemyBackend(Bot),
        read_schema=BotRead,
        create_schema=BotCreate,
        update_schema=BotUpdate,
        policy=BotPolicy(),
        operations={"list", "get", "create", "update", "delete"},
        bulk={"get", "create", "update", "delete"},
        partial=True,
        selectable_fields=True,
        search_fields={"name", "description"},
        sort_fields={"id", "name", "added_at", "updated_at"},
        filter_fields={
            "id": FilterField(int, {"==", "IN"}),
            "user_id": FilterField(int, {"==", "IN"}),
            "name": FilterField(str, {"==", "CONTAINS"}),
            "visibility": FilterField(str, {"=="}),
            "added_at": FilterField(int, {"==", ">=", "<="}),
        },
    )
    avatar_errors = ("AVATAR_URL_INVALID",)
    document_crud_errors(api, resource, create=avatar_errors, update=avatar_errors)

    @resource.hook("before_create")
    async def assign_owner(ctx, values):
        values["user_id"] = ctx.principal.id
        return _prepare_values(ctx, values)

    @resource.hook("after_create")
    async def record_creation(ctx, bot):
        record(ctx.session, "bot_created", user_id=bot.user_id, bot_id=bot.id)

    @resource.hook("before_delete")
    async def record_deletion(ctx, bot):
        record(ctx.session, "bot_deleted", user_id=bot.user_id, bot_id=bot.id, reason="explicit")

    @resource.hook("before_update")
    async def validate_update(ctx, values):
        return _prepare_values(ctx, values)

    @api.action(
        "GET", "/bots/{object_id}/avatar", policy=BotPolicy(), summary="Get a bot avatar",
        responses={
            **{media: ResponseSpec("SUCCESS", f"Avatar image bytes ({media}).", content_type=media)
               for media in sorted(AVATAR_TYPES)},
            **bearer_errors(),
            "invalid_id": ResponseSpec("INVALID_REQUEST", "Invalid bot identifier."),
            "not_found": ResponseSpec("OBJECT_NOT_FOUND", "No accessible bot avatar was found."),
            **application_errors("AVATAR_UNAVAILABLE"),
        },
    )
    async def avatar(ctx):
        try:
            bot_id = TypeAdapter(int).validate_python(ctx.path_params["object_id"])
        except ValidationError as exc:
            raise CursedError(ctx.codes.INVALID_REQUEST, "Invalid bot identifier.") from exc
        if not 0 < bot_id <= 2**64 - 1:
            raise CursedError(ctx.codes.INVALID_REQUEST, "Invalid bot identifier.")
        async with api.session_factory() as session:
            bot = await resource.backend.get(session, bot_id, scope=visible_bots(ctx.principal))
            source = bot.avatar_url if bot is not None else None
        if source is None:
            raise CursedError(ctx.codes.OBJECT_NOT_FOUND)
        try:
            media_type, content = await fetch_avatar(source)
        except AvatarUnavailable as exc:
            raise CursedError(ctx.codes.AVATAR_UNAVAILABLE) from exc
        return ctx.respond(media_type, response=Response(
            content,
            media_type=media_type,
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        ))

    return resource

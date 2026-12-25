from cursedapi.auth import Policy
from cursedapi.filtering import FilterField
from cursedapi.fastapi import ResponseSpec
from cursedapi.sqlalchemy import SQLAlchemyBackend
from cursedapi import CursedError
from sqlalchemy.exc import IntegrityError

from byokchat.api.responses import bearer_errors, document_crud_errors
from byokchat.auth.passwords import hash_password
from byokchat.statistics.service import deleting_account
from byokchat.users.models import User
from byokchat.users.schemas import UserCreate, UserPatch, UserRead, UserSettingsUpdate


class UserPolicy(Policy):
    def authorize(self, ctx) -> bool:
        identity = ctx.principal
        return identity is not None and (identity.is_admin or ctx.operation == "get")

    def scope(self, ctx):
        return None if ctx.principal.is_admin else User.id == ctx.principal.id


class UserBackend(SQLAlchemyBackend):
    async def update(self, session, obj, values):
        values = dict(values)
        if "prompt_rules_default" in values or "prompt_rule_overrides" in values:
            overrides = {} if "prompt_rules_default" in values else obj.prompt_rule_overrides.copy()
            for name, enabled in values.get("prompt_rule_overrides", {}).items():
                if enabled is None:
                    overrides.pop(name, None)
                else:
                    overrides[name] = enabled
            values["prompt_rule_overrides"] = overrides
        return await super().update(session, obj, values)


def register(api):
    backend = UserBackend(User)

    @api.action(
        "GET", "/users/me", summary="Get the current user",
        responses={
            "profile": ResponseSpec("SUCCESS", "The authenticated user's profile.", UserRead, response_key="user"),
            **bearer_errors(),
            "not_found": ResponseSpec("OBJECT_NOT_FOUND", "The account no longer exists."),
        },
    )
    async def profile(ctx):
        async with ctx.request.app.state.session_factory() as db:
            user = await db.get(User, ctx.principal.id)
            if user is None:
                raise CursedError(ctx.codes.OBJECT_NOT_FOUND)
        return ctx.respond("profile", data=user)

    @api.action(
        "PATCH", "/users/me", input_schema=UserSettingsUpdate, backend=backend, transactional=True,
        summary="Update the current user's chat preferences",
        responses={
            "updated": ResponseSpec("EDITED", "Saved account preferences.", UserRead, response_key="user"),
            **bearer_errors(),
            "not_found": ResponseSpec("OBJECT_NOT_FOUND", "The account no longer exists."),
        },
    )
    async def update_profile(ctx, settings):
        user = await ctx.session.get(User, ctx.principal.id, with_for_update=True)
        if user is None:
            raise CursedError(ctx.codes.OBJECT_NOT_FOUND)
        await backend.update(ctx.session, user, settings.model_dump(exclude_unset=True))
        return ctx.respond("updated", data=user)

    users = api.add_resource(
        "/users",
        singular="user",
        plural="users",
        backend=backend,
        read_schema=UserRead,
        create_schema=UserCreate,
        update_schema=UserPatch,
        operations={"list", "get", "create", "update", "delete"},
        bulk={"get", "create", "update", "delete"},
        partial=True,
        policy=UserPolicy(),
        hide_forbidden=True,
        selectable_fields=True,
        search_fields={"email", "role"},
        sort_fields={"id", "email", "role", "added_at", "updated_at"},
        filter_fields={
            "email": FilterField(str, {"==", "CONTAINS"}),
            "role": FilterField(str, {"==", "IN"}),
            "added_at": FilterField(int, {"==", ">=", "<=", "BETWEEN"}),
            "updated_at": FilterField(int, {"==", ">=", "<=", "BETWEEN"}),
        },
    )
    email_errors = ("ACCOUNT_EMAIL_TAKEN",)
    document_crud_errors(api, users, create=email_errors, update=email_errors)

    @users.hook("before_delete")
    async def record_deletion(ctx, user):
        await deleting_account(ctx.session, user.id)

    @users.hook("before_create")
    async def store_password(ctx, values):
        values["password"] = await hash_password(values["password"].get_secret_value())
        return values

    @api.map_exception(IntegrityError)
    def user_email_conflict(ctx, exc):
        if ctx.resource is users and ctx.operation in {"create", "update"}:
            return CursedError(ctx.codes.ACCOUNT_EMAIL_TAKEN)

from cursedapi.auth import Policy
from cursedapi.filtering import FilterField
from cursedapi.fastapi import ResponseSpec
from cursedapi.sqlalchemy import SQLAlchemyBackend
from cursedapi import CursedError
from sqlalchemy.exc import IntegrityError

from byokchat.api.responses import bearer_errors, document_crud_errors
from byokchat.auth.passwords import hash_password
from byokchat.users.models import User
from byokchat.users.schemas import UserCreate, UserPatch, UserRead


class UserPolicy(Policy):
    def authorize(self, ctx) -> bool:
        identity = ctx.principal
        return identity is not None and (identity.is_admin or ctx.operation == "get")

    def scope(self, ctx):
        return None if ctx.principal.is_admin else User.id == ctx.principal.id


def register(api):
    backend = SQLAlchemyBackend(User)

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

    @users.hook("before_create")
    async def store_password(ctx, values):
        values["password"] = await hash_password(values["password"].get_secret_value())
        return values

    @api.map_exception(IntegrityError)
    def user_email_conflict(ctx, exc):
        if ctx.resource is users and ctx.operation in {"create", "update"}:
            return CursedError(ctx.codes.ACCOUNT_EMAIL_TAKEN)

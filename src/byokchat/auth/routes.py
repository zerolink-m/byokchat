from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.fastapi import ResponseSpec
from fastapi import Request

from byokchat.api.responses import EmptyData, bearer_errors
from byokchat.auth import service
from byokchat.auth.schemas import (
    AccessTokenData, Credentials, Login, LoginTokenData, PasswordChange, RefreshTokenData,
)
from byokchat.auth.service import Identity
from byokchat.auth.tokens import AuthFailure
from byokchat.sessions.routes import register as register_sessions
from byokchat.users.routes import register as register_users


_PUBLIC_PATHS = {"/auth/register", "/auth/login", "/auth/refresh", "/health", "/version"}


class SignedInPolicy(Policy):
    def authorize(self, ctx) -> bool:
        return ctx.principal is not None


async def principal(request: Request) -> Identity | None:
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path).removeprefix("/v1")
    if path in _PUBLIC_PATHS:
        return None
    if (request.method == "OPTIONS" or path.startswith("/_cursed/schema/")) and (
        "authorization" not in request.headers
    ):
        return None
    return await service.authenticate_access(request)


def register(api):
    @api.map_exception(AuthFailure)
    def authentication_error(ctx, exc):
        return CursedError(
            getattr(ctx.codes, exc.code),
            exc.message,
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )

    @api.action(
        "POST", "/auth/register", input_schema=Credentials, summary="Register an account",
        responses={
            "registered": ResponseSpec("CREATED", "Account and session created. Returns only a refresh token.",
                                       RefreshTokenData),
            "email_conflict": ResponseSpec("CONFLICT", "The email is already registered."),
        },
    )
    async def register_account(ctx, credentials):
        data = await service.register_user(
            ctx.request, credentials.email, credentials.password.get_secret_value(),
        )
        return ctx.respond("registered", data=data, headers={"Cache-Control": "no-store"})

    @api.action(
        "POST", "/auth/login", input_schema=Login, summary="Log in",
        responses={
            "logged_in": ResponseSpec("AUTHORIZED", "Session created. Returns both tokens.", LoginTokenData),
            "invalid_credentials": ResponseSpec("TOKEN_ERROR", "Incorrect email or password."),
        },
    )
    async def login(ctx, credentials):
        data = await service.login_user(
            ctx.request, credentials.email, credentials.password.get_secret_value(),
        )
        return ctx.respond("logged_in", data=data, headers={"Cache-Control": "no-store"})

    @api.action(
        "POST", "/auth/refresh", summary="Refresh access",
        description="Send the refresh token in the Authorization: Bearer header.",
        responses={
            "refreshed": ResponseSpec("TOKEN_REFRESHED", "Returns a new access token.", AccessTokenData),
            **bearer_errors("refresh"),
        },
    )
    async def refresh(ctx):
        data = await service.refresh_access(ctx.request)
        return ctx.respond("refreshed", data=data, headers={"Cache-Control": "no-store"})

    @api.action(
        "PATCH",
        "/auth/password",
        policy=SignedInPolicy(),
        input_schema=PasswordChange,
        summary="Change the current password",
        responses={
            "changed": ResponseSpec("PASSWORD_CHANGED", "Password changed and other sessions revoked.", EmptyData),
            **bearer_errors(),
            "invalid_token": ResponseSpec("TOKEN_ERROR", "Invalid access token or incorrect current password."),
        },
    )
    async def password(ctx, credentials):
        await service.change_password(
            ctx.request, ctx.principal, credentials.old_password.get_secret_value(),
            credentials.new_password.get_secret_value(),
        )
        return ctx.respond("changed", data={})

    register_users(api)
    register_sessions(api)

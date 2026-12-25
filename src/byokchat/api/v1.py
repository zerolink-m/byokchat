from cursedapi.fastapi import CursedAPI
from fastapi.responses import JSONResponse

from byokchat.analysis import routes as analysis
from byokchat.generation import settings as generation_settings
from byokchat.statistics import routes as statistics
from byokchat.api import system
from byokchat.api.codes import register_application_codes
from byokchat.auth import routes as auth
from byokchat.bots import routes as bots
from byokchat.conversations import routes as conversations
from byokchat.files import routes as files
from byokchat.generation import routes as generation
from byokchat.messages import routes as messages
from byokchat.prompt_templates import routes as prompt_templates
from byokchat.providers import routes as providers
from byokchat.version import VERSION


class ChatAPI(CursedAPI):
    def openapi(self):
        schema = super().openapi()
        files.document_request_body(schema)
        return schema

    async def map_error(self, ctx, exc):
        error = await super().map_error(ctx, exc)
        if (
            error is not None and ctx.resource is not None
            and ctx.operation in {"create", "update", "delete"}
            and ("ids" in ctx.path_params or ctx.request.url.path.endswith("/bulk"))
        ):
            error.details.setdefault("code", error.code.code)
        return error


def create_api(settings, session_factory):
    api = ChatAPI(
        spec_version="1.2", principal=auth.principal, session_factory=session_factory,
        title="BYOK Chat API", version=VERSION, base_url="/v1",
        openapi_url=None,
        authentication="Use an access JWT in Authorization: Bearer for protected operations. "
        "POST /auth/refresh accepts a refresh JWT in the same header.",
    )
    register_application_codes(api)
    api.app.state.settings = settings
    api.app.state.session_factory = session_factory

    @api.app.get("/openapi.json", include_in_schema=False)
    async def openapi():
        return JSONResponse(api.openapi())

    @api.app.middleware("http")
    async def prevent_shared_cache(request, call_next):
        response = await call_next(request)
        if request.url.path not in {"/v1/health", "/v1/version"}:
            response.headers["Cache-Control"] = "no-store"
        return response

    system.register(api)
    auth.register(api)
    providers.register(api)
    prompt_templates.register(api)
    bots.register(api)
    parent = conversations.register(api)
    generation_settings.register(api)
    statistics.register(api)
    analysis.register(api, parent)
    messages.register(api, parent)
    generation.register(api)
    files.register(api)
    return api

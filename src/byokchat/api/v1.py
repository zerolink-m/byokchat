from cursedapi.fastapi import CursedAPI

from byokchat.api import system
from byokchat.auth import routes as auth
from byokchat.bots import routes as bots
from byokchat.conversations import routes as conversations
from byokchat.generation import routes as generation
from byokchat.messages import routes as messages
from byokchat.providers import routes as providers
from byokchat.version import VERSION


def create_api(settings, session_factory):
    api = CursedAPI(
        spec_version="1.2", principal=auth.principal, session_factory=session_factory,
        title="BYOK Chat API", version=VERSION, base_url="/v1",
        authentication="Use an access JWT in Authorization: Bearer for protected operations. "
        "POST /auth/refresh accepts a refresh JWT in the same header.",
    )
    api.app.state.settings = settings
    api.app.state.session_factory = session_factory

    @api.app.middleware("http")
    async def prevent_shared_cache(request, call_next):
        response = await call_next(request)
        if request.url.path not in {"/v1/health", "/v1/version"}:
            response.headers["Cache-Control"] = "no-store"
        return response

    system.register(api)
    auth.register(api)
    providers.register(api)
    bots.register(api)
    parent = conversations.register(api)
    messages.register(api, parent)
    generation.register(api)
    return api

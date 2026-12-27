import asyncio
import logging
from contextlib import asynccontextmanager
from functools import partial

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse

from byokchat.analysis.explanation_worker import process_explanation_queue
from byokchat.analysis.worker import process_queue
from byokchat.api.v1 import create_api
from byokchat.db.session import create_database
from byokchat.generation.service import recover_abandoned
from byokchat.providers.service import refresh_catalogs
from byokchat.sessions.service import cleanup_sessions
from byokchat.settings import Settings
from byokchat.version import VERSION


logger = logging.getLogger(__name__)


async def periodic(callback, interval):
    while True:
        delay = interval
        try:
            requested = await callback()
            if interval is None:
                delay = requested
        except Exception as error:
            logger.warning("Background job %s failed (%s)", callback.func.__name__, type(error).__name__)
        await asyncio.sleep(delay or 60)


def create_app(settings: Settings | None = None, *, session_factory=None) -> FastAPI:
    settings = settings or Settings()
    engine = None
    if session_factory is None:
        engine, session_factory = create_database(settings.database_url)
    api = create_api(settings, session_factory)

    @asynccontextmanager
    async def lifespan(app):
        jobs = []
        if settings.background_jobs:
            callbacks = [
                (partial(process_queue, session_factory, timeout=settings.provider_timeout_seconds), None),
                (partial(process_explanation_queue, session_factory, timeout=settings.provider_timeout_seconds), None),
                (partial(cleanup_sessions, session_factory, idle_days=settings.session_idle_days),
                 settings.session_cleanup_interval_seconds),
                (partial(refresh_catalogs, session_factory, timeout=settings.provider_timeout_seconds,
                         interval_seconds=settings.providers_catalog_interval_seconds),
                 settings.providers_catalog_interval_seconds),
                (partial(recover_abandoned, session_factory),
                 settings.generation_cleanup_interval_seconds),
            ]
            jobs = [asyncio.create_task(periodic(callback, interval)) for callback, interval in callbacks]
        try:
            yield
        finally:
            for task in jobs:
                task.cancel()
            if jobs:
                await asyncio.gather(*jobs, return_exceptions=True)
            if engine is not None:
                await engine.dispose()

    app = FastAPI(version=VERSION, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.cursed_api = api

    @app.get("/docs", response_class=HTMLResponse, include_in_schema=False)
    async def docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title="BYOK Chat API")

    @app.get("/openapi.json", include_in_schema=False)
    async def openapi():
        return JSONResponse(api.openapi())

    app.mount("/v1", api.app)
    return app

from typing import Literal

from cursedapi.fastapi import ResponseSpec
from pydantic import BaseModel

from byokchat.version import VERSION


class HealthData(BaseModel):
    status: Literal["ok"]


class VersionData(BaseModel):
    version: str
    api_versions: list[str]
    cursedapi_version: str


def register(api):
    @api.action(
        "GET", "/health", summary="Check service health",
        responses={"healthy": ResponseSpec("SUCCESS", "The HTTP service is running.", HealthData)},
    )
    async def health(ctx):
        return ctx.respond("healthy", data={"status": "ok"})

    @api.action(
        "GET", "/version", summary="Get service version",
        responses={"version": ResponseSpec("SUCCESS", "Application and API versions.", VersionData)},
    )
    async def version(ctx):
        return ctx.respond("version", data={
            "version": VERSION, "api_versions": ["v1"], "cursedapi_version": "1.2",
        })

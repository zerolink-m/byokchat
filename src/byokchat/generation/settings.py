from cursedapi import CursedError
from cursedapi.fastapi import ResponseSpec
from cursedapi.sqlalchemy import SQLAlchemyBackend

from byokchat.auth.policy import AdminPolicy
from byokchat.api.responses import bearer_errors
from byokchat.providers.catalog import BUILTIN_FALLBACK_LIMITS, effective_settings
from byokchat.providers.schemas import LimitsPatch, SamplingPatch
from byokchat.providers.service import update_overrides
from byokchat.service_settings import ServiceSettings

BUILTIN_GENERATION_DEFAULTS = {"temperature": 0.8, "top_p": 1.0}


class GenerationSettingsPatch(LimitsPatch, SamplingPatch):
    pass


def _settings(row):
    limits = effective_settings({}, fallback_limits=row.fallback_limits if row else BUILTIN_FALLBACK_LIMITS)
    defaults = {**BUILTIN_GENERATION_DEFAULTS, **(row.generation_defaults if row else {})}
    defaults["default_output_tokens"] = defaults.pop("max_output_tokens", None)
    return {**limits, **defaults}


def register(api):
    backend = SQLAlchemyBackend(ServiceSettings)
    errors = {**bearer_errors(), "forbidden": ResponseSpec("FORBIDDEN", "Administrator access required.")}

    @api.action(
        "GET", "/admin/settings/generation", policy=AdminPolicy(), backend=backend,
        summary="Read generation defaults and fallback token limits",
        responses={
            "settings": ResponseSpec("SUCCESS", "Generation settings.", GenerationSettingsPatch, response_key="settings"),
            **errors,
        },
    )
    async def get_generation(ctx):
        row = await ctx.session.get(ServiceSettings, 1)
        return ctx.respond("settings", data=_settings(row))

    @api.action(
        "PATCH", "/admin/settings/generation", policy=AdminPolicy(), backend=backend, transactional=True,
        input_schema=GenerationSettingsPatch, summary="Change generation defaults and fallback token limits",
        responses={
            "updated": ResponseSpec("EDITED", "Generation settings saved.", GenerationSettingsPatch, response_key="settings"),
            "invalid": ResponseSpec("VALIDATION_ERROR", "Invalid token limits."),
            **errors,
        },
    )
    async def patch_generation(ctx, payload):
        row = await ctx.session.get(ServiceSettings, 1, with_for_update=True)
        if row is None:
            row = ServiceSettings(id=1, generation_defaults={}, fallback_limits={})
            ctx.session.add(row)
        limits, defaults = update_overrides(row.fallback_limits, row.generation_defaults, payload.model_dump(exclude_unset=True))
        try:
            LimitsPatch.model_validate(limits)
        except ValueError as exc:
            raise CursedError(ctx.codes.VALIDATION_ERROR, "Invalid fallback limits.") from exc
        if limits != row.fallback_limits:
            from byokchat.analysis.state import fallback_changing
            await fallback_changing(ctx.session, row, limits)
        row.fallback_limits, row.generation_defaults = limits, defaults
        return ctx.respond("updated", data=_settings(row))

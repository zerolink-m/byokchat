from cursedapi import CursedError
from cursedapi.fastapi import ResponseSpec
from cursedapi.sqlalchemy import SQLAlchemyBackend
from sqlalchemy import select

from byokchat.analysis.explanation_read import published_run, read_explanations
from byokchat.analysis.explanation_state import invalidate_explanation_config, queue_explanation
from byokchat.analysis.schemas import (
    AnalysisExplanationsRead, AnalysisSettingsPatch, AnalysisSettingsRead, AnalysisTriggerRead, ExplanationSettings,
)
from byokchat.analysis.state import invalidate_config, queue_analysis
from byokchat.auth.policy import AdminPolicy
from byokchat.api.responses import application_errors, bearer_errors
from byokchat.conversations.models import Conversation
from byokchat.conversations.routes import ConversationPolicy, conversation_owner
from byokchat.providers.catalog import BUILTIN_FALLBACK_LIMITS, effective_settings
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings
from byokchat.users.models import User


_VERSION_FIELDS = {"analysis_provider_id", "analysis_model", "analysis_output_tokens", "real_nsfw_rules"}


async def _conversation(ctx, *, read_only=False):
    cid = ctx.path_params["object_id"]
    if not 0 < cid <= 2**64 - 1:
        raise CursedError(ctx.codes.CHAT_CONVERSATION_NOT_FOUND)
    query = select(Conversation).where(Conversation.id == cid, *conversation_owner(ctx.principal))
    # Under READ COMMITTED, keep the revision stable until all citation slices are read.
    chat = await ctx.session.scalar(query.with_for_update(read=read_only))
    if chat is None:
        raise CursedError(ctx.codes.CHAT_CONVERSATION_NOT_FOUND)
    return chat


async def _configuration_error(session, settings, *, explanations=True):
    if not settings.analysis_provider_id:
        return "CHAT_PROVIDER_NOT_FOUND"
    provider = await session.scalar(select(Provider).join(User).where(
        Provider.id == settings.analysis_provider_id, User.role == "admin",
    ))
    if provider is None:
        return "CHAT_PROVIDER_NOT_FOUND"
    model = provider.models.get(settings.analysis_model)
    if not isinstance(model, dict) or not model.get("available", True):
        return "MODEL_UNAVAILABLE"
    limits = effective_settings(model, provider.response_type, BUILTIN_FALLBACK_LIMITS | settings.fallback_limits)
    reserve = settings.analysis_output_tokens
    if explanations and settings.analysis_explanations_enabled:
        reserve = max(reserve, settings.analysis_explanation_output_tokens)
    if reserve >= limits["context_window"] or reserve > limits["max_output_tokens"]:
        return "OUTPUT_LIMIT_EXCEEDED"
    return None


async def _settings(ctx, *, lock=False):
    settings = await ctx.session.get(ServiceSettings, 1, with_for_update=lock)
    if settings is None:
        raise CursedError(ctx.codes.SERVICE_UNAVAILABLE, "Analysis settings are not initialized.")
    return settings


def _response(ctx, settings, error):
    data = AnalysisSettingsRead.model_validate(settings)
    data.configuration_error = error
    return ctx.respond("settings", data=data)


def register(api, conversation_resource=None):
    backend = SQLAlchemyBackend(ServiceSettings)
    errors = {
        **bearer_errors(),
        "uninitialized": ResponseSpec("SERVICE_UNAVAILABLE", "Analysis settings are not initialized."),
    }
    admin_errors = {**errors, "forbidden": ResponseSpec("FORBIDDEN", "Administrator access required.")}
    target_errors = application_errors("CHAT_PROVIDER_NOT_FOUND", "MODEL_UNAVAILABLE", "OUTPUT_LIMIT_EXCEEDED")

    @api.action(
        "GET", "/admin/settings/analysis", policy=AdminPolicy(), backend=backend,
        summary="Read analysis settings and configuration errors",
        responses={
            "settings": ResponseSpec("SUCCESS", "Analysis settings.", AnalysisSettingsRead, response_key="settings"),
            **admin_errors,
        },
    )
    async def get_settings(ctx):
        settings = await _settings(ctx)
        return _response(ctx, settings, await _configuration_error(ctx.session, settings))

    @api.action(
        "PATCH", "/admin/settings/analysis", policy=AdminPolicy(), backend=backend,
        input_schema=AnalysisSettingsPatch, transactional=True, summary="Update analysis settings",
        description="Only administrator-owned providers can analyze chats. Omitted thresholds are retained.",
        responses={
            "settings": ResponseSpec("EDITED", "Updated settings.", AnalysisSettingsRead, response_key="settings"),
            **admin_errors, **target_errors,
        },
    )
    async def patch_settings(ctx, payload):
        settings = await _settings(ctx, lock=True)
        changes = payload.model_dump(exclude_unset=True)
        if "real_nsfw_rules" in changes:
            changes["real_nsfw_rules"] = settings.real_nsfw_rules | changes["real_nsfw_rules"]
        changed = {key for key, value in changes.items() if getattr(settings, key) != value}
        for key in changed:
            setattr(settings, key, changes[key])
        with ctx.session.no_autoflush:
            error = await _configuration_error(ctx.session, settings)
        if error and (settings.analysis_enabled or changes.get("analysis_model") or (
            changes.get("analysis_provider_id") and (settings.analysis_model or error == "CHAT_PROVIDER_NOT_FOUND")
        )):
            raise CursedError(ctx.codes[error])
        if changed & _VERSION_FIELDS:
            await invalidate_config(ctx.session, settings)
        if changed & ExplanationSettings.model_fields.keys():
            await invalidate_explanation_config(ctx.session, settings)
        return _response(ctx, settings, error)

    @api.action(
        "POST", "/conversations/{object_id:int}/analyze", resource=conversation_resource,
        policy=AdminPolicy(), backend=SQLAlchemyBackend(Conversation), transactional=True,
        summary="Queue a complete recheck of the active conversation history",
        responses={
            "accepted": ResponseSpec("ACCEPTED", "Analysis queued.", AnalysisTriggerRead, response_key="analysis"),
            "busy": ResponseSpec("OPERATION_IN_PROGRESS", "Analysis is already in progress."),
            "disabled": ResponseSpec("FUNCTION_DISABLED", "Analysis is disabled."),
            **admin_errors, **target_errors, **application_errors("CHAT_CONVERSATION_NOT_FOUND"),
        },
    )
    async def analyze(ctx):
        conversation = await _conversation(ctx)
        settings = await _settings(ctx)
        if not settings.analysis_enabled:
            raise CursedError(ctx.codes.FUNCTION_DISABLED)
        error = await _configuration_error(ctx.session, settings, explanations=False)
        if error:
            raise CursedError(ctx.codes[error])
        if conversation.analysis_status == "processing":
            raise CursedError(ctx.codes.OPERATION_IN_PROGRESS)
        await queue_analysis(ctx.session, conversation)
        return ctx.respond("accepted", data={
            "conversation_id": conversation.id,
            "status": conversation.analysis_status,
            "source_revision": conversation.analysis_source_revision,
        })

    @api.action(
        "GET", "/conversations/{object_id:int}/analysis/explanations", resource=conversation_resource,
        policy=ConversationPolicy(), backend=SQLAlchemyBackend(Conversation),
        summary="Read current explanations and verified citations without queuing work",
        responses={
            "explanations": ResponseSpec("SUCCESS", "Analysis explanations.", AnalysisExplanationsRead,
                                         response_key="explanations"),
            **errors, **application_errors("CHAT_CONVERSATION_NOT_FOUND"),
        },
    )
    async def explanations(ctx):
        chat = await _conversation(ctx, read_only=True)
        data = await read_explanations(ctx.session, chat, await _settings(ctx, lock={"read": True}))
        return ctx.respond("explanations", data=data)

    @api.action(
        "POST", "/conversations/{object_id:int}/analysis/explain", resource=conversation_resource,
        policy=AdminPolicy(), backend=SQLAlchemyBackend(Conversation), transactional=True,
        summary="Queue explanations for the published numeric analysis",
        responses={
            "accepted": ResponseSpec("ACCEPTED", "Explanations queued.", AnalysisTriggerRead, response_key="analysis"),
            "busy": ResponseSpec("OPERATION_IN_PROGRESS", "Explanations are already queued or processing."),
            "disabled": ResponseSpec("FUNCTION_DISABLED", "Analysis or explanations are disabled."),
            "stale": ResponseSpec("CONFLICT", "A current numeric analysis is required."),
            **admin_errors, **target_errors, **application_errors("CHAT_CONVERSATION_NOT_FOUND"),
        },
    )
    async def explain(ctx):
        chat = await _conversation(ctx)
        settings = await _settings(ctx, lock={"read": True})
        if not settings.analysis_enabled or not settings.analysis_explanations_enabled:
            raise CursedError(ctx.codes.FUNCTION_DISABLED)
        error = await _configuration_error(ctx.session, settings)
        if error:
            raise CursedError(ctx.codes[error])
        if not await published_run(ctx.session, chat):
            raise CursedError(ctx.codes.CONFLICT, "A current numeric analysis is required.")
        try:
            row = await queue_explanation(ctx.session, chat, settings, force=True)
        except RuntimeError as exc:
            raise CursedError(ctx.codes.OPERATION_IN_PROGRESS) from exc
        except ValueError as exc:
            raise CursedError(ctx.codes.CONFLICT) from exc
        return ctx.respond("accepted", data={
            "conversation_id": chat.id, "status": row.status, "source_revision": row.source_revision,
        })

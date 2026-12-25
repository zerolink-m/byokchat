from types import SimpleNamespace

from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.fastapi import ResponseSpec
from cursedapi.filtering import FilterField
from cursedapi.sqlalchemy import SQLAlchemyBackend
from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError

from byokchat.api.responses import application_errors, bearer_errors, document_crud_errors
from byokchat.analysis.state import provider_changing
from byokchat.db.base import unix_now
from byokchat.outbound.urls import OutboundURLError, validate_url
from byokchat.providers.catalog import effective_catalog
from byokchat.providers.client import PROVIDER_CONNECTION_CODES, ProviderError, discover_models
from byokchat.providers.models import Provider
from byokchat.providers.schemas import (
    CatalogData, ModelSettingsData, ModelSettingsPatchBody, ProviderCreate, ProviderPatch, ProviderRead,
)
from byokchat.providers.service import apply_model_settings, merge_catalog, patch_one_model
from byokchat.users.models import User


class ProviderPolicy(Policy):
    def authorize(self, ctx):
        return ctx.principal is not None

    def scope(self, ctx):
        if ctx.principal.role == "admin":
            return None
        return Provider.user_id == ctx.principal.id


def _timeout(ctx):
    return getattr(ctx.request.app.state.settings, "provider_timeout_seconds", 60)


async def _allow_private(ctx, user_id):
    if user_id == ctx.principal.id:
        return ctx.principal.role == "admin"
    return await ctx.session.scalar(select(User.role).where(User.id == user_id)) == "admin"


async def _validate_endpoint(ctx, base_url, *, allow_private):
    try:
        return await validate_url(base_url, allow_private=allow_private, provider=True)
    except OutboundURLError as exc:
        raise CursedError(
            ctx.codes.PROVIDER_URL_REJECTED, details={"fields": {"base_url": {"error": str(exc)}}},
        ) from exc


def _catalog_with_settings(ctx, current, submitted):
    try:
        return apply_model_settings(current, submitted)
    except ValueError as exc:
        raise CursedError(
            ctx.codes.PROVIDER_MODEL_SETTINGS_INVALID, details={"fields": {"models": {"error": str(exc)}}},
        ) from exc


async def _provider(ctx, *, lock=False):
    query = select(Provider).where(Provider.id == ctx.path_params["provider_id"])
    if ctx.principal.role != "admin":
        query = query.where(Provider.user_id == ctx.principal.id)
    provider = await ctx.session.scalar(query.with_for_update() if lock else query)
    if provider is None:
        raise CursedError(ctx.codes.OBJECT_NOT_FOUND)
    return provider


def register(api):
    backend = SQLAlchemyBackend(Provider)
    resource = api.add_resource(
        "/providers",
        singular="provider",
        plural="providers",
        backend=backend,
        read_schema=ProviderRead,
        create_schema=ProviderCreate,
        update_schema=ProviderPatch,
        operations={"get", "list", "create", "update", "delete"},
        bulk={"get", "create", "update", "delete"},
        partial=True,
        max_bulk=20,
        policy=ProviderPolicy(),
        hide_forbidden=True,
        selectable_fields=True,
        search_fields={"base_url"},
        sort_fields={"id", "added_at", "updated_at", "base_url"},
        filter_fields={
            "id": FilterField("int", {"==", "!=", ">", "<"}),
            "base_url": FilterField("string", {"==", "CONTAINS"}),
            "api_type": FilterField("string", {"==", "!="}),
            "response_type": FilterField("string", {"==", "!="}),
        },
    )
    settings_errors = ("PROVIDER_URL_REJECTED", "PROVIDER_MODEL_SETTINGS_INVALID")
    document_crud_errors(api, resource, create=settings_errors, update=settings_errors)

    @resource.hook("before_create")
    async def prepare_create(ctx, values):
        values["user_id"] = ctx.principal.id
        allow_private = ctx.principal.role == "admin"
        values["base_url"] = await _validate_endpoint(ctx, values["base_url"], allow_private=allow_private)
        values["models"] = _catalog_with_settings(ctx, {}, values["models"])
        target = SimpleNamespace(**values)
        try:
            discovered = await discover_models(target, allow_private=allow_private, timeout=_timeout(ctx))
        except ProviderError:
            return values
        values["models"] = merge_catalog(values["models"], discovered)
        values["models_synced_at"] = unix_now()
        return values

    @resource.override("update")
    async def update_provider(ctx, provider, values):
        if "models" in values:
            values["models"] = _catalog_with_settings(ctx, provider.models, values["models"])
        endpoint_changed = (
            values.get("base_url", provider.base_url) != provider.base_url
            or values.get("auth_key", provider.auth_key) != provider.auth_key
        )
        if endpoint_changed:
            allow_private = await _allow_private(ctx, provider.user_id)
            base_url = await _validate_endpoint(
                ctx, values.get("base_url", provider.base_url), allow_private=allow_private,
            )
            values["base_url"] = base_url
            models = values.get("models", provider.models)
            target = SimpleNamespace(
                base_url=base_url,
                auth_key=values.get("auth_key", provider.auth_key),
                models=models,
                response_type=values.get("response_type", provider.response_type),
            )
            try:
                discovered = await discover_models(target, allow_private=allow_private, timeout=_timeout(ctx))
            except ProviderError:
                values["models"] = merge_catalog(models, {})
                values["models_synced_at"] = None
            else:
                values["models"] = merge_catalog(models, discovered)
                values["models_synced_at"] = unix_now()
        await provider_changing(ctx.session, provider, values)
        return await backend.update(ctx.session, provider, values)

    @resource.hook("before_delete")
    async def retire_analysis_provider(ctx, provider):
        await provider_changing(ctx.session, provider)

    catalog_errors = {
        **bearer_errors(),
        "not_found": ResponseSpec("OBJECT_NOT_FOUND", "Provider not found or inaccessible."),
    }

    @api.action(
        "GET", "/providers/{provider_id:int}/models", resource=resource, summary="Read a model catalog",
        responses={
            "catalog": ResponseSpec("SUCCESS", "Saved models and the last synchronization time.", CatalogData),
            **catalog_errors,
        },
    )
    async def list_models(ctx):
        provider = await _provider(ctx)
        return ctx.respond("catalog", data={
            "models": effective_catalog(provider.models, provider.response_type),
            "models_synced_at": provider.models_synced_at,
        })

    @api.action(
        "PATCH", "/providers/{provider_id:int}/models/settings", resource=resource,
        input_schema=ModelSettingsPatchBody, transactional=True, summary="Update settings for one model",
        responses={
            "updated_model": ResponseSpec("EDITED", "Model settings saved.", ModelSettingsData, response_key="model"),
            **catalog_errors, **application_errors("PROVIDER_MODEL_SETTINGS_INVALID"),
        },
    )
    async def patch_model(ctx, payload):
        provider = await _provider(ctx, lock=True)
        model_id = payload.model_id
        if model_id not in provider.models:
            raise CursedError(ctx.codes.OBJECT_NOT_FOUND)
        changes = payload.settings.model_dump(exclude_unset=True)
        try:
            models = patch_one_model(provider.models, model_id, changes)
        except ValueError as exc:
            raise CursedError(ctx.codes.PROVIDER_MODEL_SETTINGS_INVALID) from exc
        await provider_changing(ctx.session, provider, {"models": models})
        provider.models = models
        stored = provider.models[model_id]
        settings = {k: v for k, v in stored.items() if k not in {"type", "available", "catalog", "generation_defaults"}}
        for key, value in stored.get("generation_defaults", {}).items():
            settings["default_output_tokens" if key == "max_output_tokens" else key] = value
        return ctx.respond("updated_model", data={"id": model_id, "settings": settings})

    @api.action(
        "POST", "/providers/{provider_id:int}/models/refresh", resource=resource, summary="Refresh a model catalog",
        responses={
            "catalog": ResponseSpec("SUCCESS", "Updated catalog with manual model settings preserved.", CatalogData),
            **catalog_errors,
            "provider_changed": ResponseSpec("STALE_DATA", "The provider configuration changed during synchronization."),
            **application_errors(*PROVIDER_CONNECTION_CODES, "PROVIDER_CATALOG_INVALID"),
        },
    )
    async def sync_models(ctx):
        provider = await _provider(ctx)
        allow_private = await _allow_private(ctx, provider.user_id)
        try:
            discovered = await discover_models(provider, allow_private=allow_private, timeout=_timeout(ctx))
        except ProviderError as exc:
            raise CursedError(ctx.codes[exc.code], str(exc)) from exc

        baseline = (provider.base_url, provider.auth_key)
        try:
            await ctx.session.refresh(provider, with_for_update=True)
        except InvalidRequestError as exc:
            raise CursedError(ctx.codes.OBJECT_NOT_FOUND) from exc
        if (provider.base_url, provider.auth_key) != baseline:
            raise CursedError(ctx.codes.STALE_DATA)
        models = merge_catalog(provider.models, discovered)
        await provider_changing(ctx.session, provider, {"models": models})
        provider.models = models
        provider.models_synced_at = unix_now()
        await ctx.session.commit()
        return ctx.respond("catalog", data={
            "models": effective_catalog(provider.models, provider.response_type),
            "models_synced_at": provider.models_synced_at,
        })

    return resource

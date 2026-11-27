from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select

from byokchat.db.base import unix_now
from byokchat.providers.client import ProviderError, discover_models
from byokchat.providers.models import Provider
from byokchat.users.models import User


def merge_catalog(current: dict, discovered: dict[str, dict]) -> dict:
    entries = {
        model_id: {**settings, "available": model_id in discovered}
        if settings.get("type") == "discovered" else {**settings}
        for model_id, settings in current.items()
    }
    for model_id in sorted(discovered):
        if model_id not in entries:
            if len(entries) == 5000:
                continue
            entries[model_id] = {"type": "discovered", "available": True}
        entry = entries[model_id]
        if entry.get("type") == "discovered":
            if discovered[model_id]:
                entry["catalog"] = discovered[model_id]
            else:
                entry.pop("catalog", None)
    return entries


def apply_model_settings(current: dict, submitted: dict) -> dict:
    entries = {key: val for key, val in current.items() if val.get("type") == "discovered"}
    for model_id, settings in submitted.items():
        if settings.get("type") == "discovered":
            existing = current.get(model_id, {})
            if existing.get("type") != "discovered":
                raise ValueError("New models must have type manual.")
            entries[model_id] = {**settings, "available": existing.get("available", True)}
            if "catalog" in existing:
                entries[model_id]["catalog"] = existing["catalog"]
        else:
            entries[model_id] = {**settings, "type": "manual", "available": True}
    if len(entries) > 5000:
        raise ValueError("A provider can have at most 5000 models.")
    return entries


@dataclass(frozen=True)
class CatalogTarget:
    id: int
    user_id: int
    base_url: str
    auth_key: str | None
    response_type: str
    models_synced_at: int | None
    models: dict

    @classmethod
    def from_provider(cls, provider: Provider) -> "CatalogTarget":
        return cls(
            provider.id, provider.user_id, provider.base_url, provider.auth_key,
            provider.response_type, provider.models_synced_at, provider.models,
        )


async def refresh_catalogs(
    session_factory: Any, *, interval_seconds: int = 3600, timeout: float = 60,
) -> None:
    cutoff = unix_now() - interval_seconds
    cursor = 0
    while True:
        async with session_factory() as session:
            rows = (
                await session.execute(
                    select(Provider, User.role).join(User, User.id == Provider.user_id)
                    .where(
                        Provider.id > cursor,
                        func.coalesce(Provider.models_synced_at, Provider.added_at) <= cutoff,
                    )
                    .order_by(Provider.id)
                    .limit(100)
                )
            ).all()
            targets = [
                (CatalogTarget.from_provider(provider), role == "admin")
                for provider, role in rows
            ]
        if not targets:
            return
        for target, allow_private in targets:
            cursor = target.id
            try:
                discovered = await discover_models(target, allow_private=allow_private, timeout=timeout)
            except ProviderError:
                continue
            async with session_factory() as session:
                async with session.begin():
                    provider = await session.get(Provider, target.id, with_for_update=True)
                    if provider is None or (
                        provider.base_url != target.base_url
                        or provider.auth_key != target.auth_key
                        or provider.models_synced_at != target.models_synced_at
                    ):
                        continue
                    provider.models = merge_catalog(provider.models, discovered)
                    provider.models_synced_at = unix_now()

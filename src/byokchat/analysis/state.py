from sqlalchemy import select, update
from sqlalchemy.orm.attributes import flag_modified

from byokchat.analysis.models import AnalysisExplanation, AnalysisRun
from byokchat.conversations.models import Conversation
from byokchat.db.base import unix_now
from byokchat.providers.catalog import effective_settings
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings


_PENDING = dict(analysis_status="pending", analysis_attempts=0, analysis_next_attempt_at=None,
                analysis_lease_until=None, analysis_error=None)


async def _retire(session, *conditions, state="stale"):
    await session.execute(update(AnalysisRun).where(
        AnalysisRun.state.in_(("running", "retry_wait")), *conditions,
    ).values(state=state, lease_token=None, finished_at=unix_now()))


async def _retire_explanations(session, condition):
    """Revoke workers and erase both published and intermediate retellings in this transaction."""
    await session.execute(update(AnalysisExplanation).where(condition).values(
        status="stale", result=None, checkpoint=None, lease_token=None, lease_until=None,
        next_attempt_at=None, error_code=None, completed_at=None,
    ))


async def invalidate_explanation_config(session, settings):
    """Fence explanation jobs without invalidating the published numeric analysis."""
    settings.explanation_config_version = (settings.explanation_config_version or 0) + 1
    await _retire_explanations(
        session, AnalysisExplanation.explanation_config_version != settings.explanation_config_version,
    )


async def queue_analysis(session, conversation, *, history_changed=False):
    """The caller holds the conversation lock. Keep the last published result intact."""
    if history_changed:
        conversation.analysis_source_revision += 1
    else:
        # Suppress the timestamp mixin's onupdate on manual rechecks.
        flag_modified(conversation, "updated_at")
    for key, value in _PENDING.items():
        setattr(conversation, key, value)
    await _retire(session, AnalysisRun.conversation_id == conversation.id,
                  state="stale" if history_changed else "cancelled")
    await _retire_explanations(session, AnalysisExplanation.conversation_id == conversation.id)


async def invalidate_analysis(session, conversation):
    await queue_analysis(session, conversation, history_changed=True)


async def invalidate_config(session, settings):
    """Completed chats become stale by version, without rewriting every historical row."""
    settings.analysis_config_version = (settings.analysis_config_version or 0) + 1
    await session.execute(update(Conversation).where(
        Conversation.analysis_status.in_(("processing", "failed")) | (Conversation.analysis_attempts > 0),
    ).values(**_PENDING, updated_at=Conversation.updated_at))
    await _retire(session, AnalysisRun.config_version != settings.analysis_config_version)
    await _retire_explanations(session, AnalysisExplanation.config_version != settings.analysis_config_version)


def _split_settings(settings, provider, *, models=None, fallback_limits=None):
    catalog = provider.models if models is None else models
    model = catalog.get(settings.analysis_model)
    if not isinstance(model, dict) or not model.get("available", True):
        return None
    fallback = settings.fallback_limits if fallback_limits is None else fallback_limits
    limits = effective_settings(model, provider.response_type, fallback)
    return tuple(limits.get(key) for key in (
        "context_window", "max_input_tokens", "max_output_tokens", "tokenizer", "output_limit_parameter",
    ))


async def provider_changing(session, provider, changes=None):
    """Compare before mutating the locked provider. None denotes a deletion."""
    settings = await session.scalar(select(ServiceSettings).where(
        ServiceSettings.id == 1, ServiceSettings.analysis_provider_id == provider.id,
    ).with_for_update())
    if settings is None:
        return
    if changes is None:
        # Keep the in-session singleton consistent with ON DELETE SET NULL, also on SQLite.
        settings.analysis_provider_id = None
    elif not any(key in changes and changes[key] != getattr(provider, key)
                 for key in ("base_url", "api_type", "response_type")):
        if "models" not in changes or _split_settings(settings, provider) == _split_settings(
            settings, provider, models=changes["models"],
        ):
            return
    await invalidate_config(session, settings)


async def fallback_changing(session, settings, limits):
    if not settings.analysis_provider_id or not settings.analysis_model or settings.fallback_limits == limits:
        return
    provider = await session.get(Provider, settings.analysis_provider_id)
    if provider and _split_settings(settings, provider) != _split_settings(settings, provider, fallback_limits=limits):
        await invalidate_config(session, settings)

import math
from collections.abc import Mapping


MAX_TOKEN_LIMIT = 10_000_000
BUILTIN_FALLBACK_LIMITS = {"context_window": 8192, "max_input_tokens": 6144, "max_output_tokens": 1024}


def _limit(value):
    return value if type(value) is int and 0 < value <= MAX_TOKEN_LIMIT else None


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _strings(value):
    if not isinstance(value, list):
        return []
    return [entry[:128] for entry in value[:128] if isinstance(entry, str) and entry]


def extract_metadata(model: Mapping) -> dict:
    """Read the optional fields supplied by OpenRouter and compatible catalogs."""
    top = _mapping(model.get("top_provider"))
    architecture = _mapping(model.get("architecture"))
    metadata = {}
    for source, maximum in (("name", 256), ("description", 2000)):
        value = model.get(source)
        if isinstance(value, str) and value:
            metadata[source] = value[:maximum]
    contexts = [value for source in (model, top)
                if (value := _limit(source.get("context_length"))) is not None]
    if contexts:
        metadata["context_window"] = min(contexts)
    for key, aliases in (
        ("max_input_tokens", ("max_input_tokens", "max_prompt_tokens")),
        ("max_output_tokens", ("max_output_tokens", "max_completion_tokens")),
    ):
        limits = [value for source in (model, top) for alias in aliases
                  if (value := _limit(source.get(alias))) is not None]
        if limits:
            metadata[key] = min(limits)
    for name, source in (
        ("supported_parameters", model), ("endpoints", model),
        ("input_modalities", architecture), ("output_modalities", architecture),
    ):
        if values := _strings(source.get(name)):
            metadata[name] = values
    if isinstance(tokenizer := architecture.get("tokenizer"), str) and tokenizer:
        metadata["tokenizer_label"] = tokenizer[:64]
    pricing = {
        name: value for name, value in _mapping(model.get("pricing")).items()
        if name in {"prompt", "completion", "request", "image"} and isinstance(value, str) and len(value) <= 64
    }
    if pricing:
        metadata["pricing"] = pricing
    defaults = {
        name: value for name, value in _mapping(model.get("default_parameters")).items()
        if name in {"temperature", "top_p", "max_output_tokens", "top_k", "frequency_penalty", "presence_penalty", "repetition_penalty"}
        and (type(value) is int and abs(value) <= MAX_TOKEN_LIMIT
             or type(value) is float and math.isfinite(value))
    }
    if defaults:
        metadata["default_parameters"] = defaults
    return metadata


def _resolve(
    settings: dict, response_type: str | None = None, fallback_limits: Mapping | None = None,
) -> dict:
    """Resolve catalog limits and safe service fallbacks without persisting overrides."""
    catalog = _mapping(settings.get("catalog"))
    fallbacks = _mapping(fallback_limits)
    effective = dict(settings)
    known_window = settings.get("context_window") or catalog.get("context_window")
    context = known_window or fallbacks.get("context_window")
    if context is not None:
        effective["context_window"] = context
        effective["max_input_tokens"] = min(
            settings.get("max_input_tokens") or catalog.get("max_input_tokens")
            or known_window or fallbacks.get("max_input_tokens") or context, context
        )
    output = settings.get("max_output_tokens") or catalog.get("max_output_tokens") or fallbacks.get("max_output_tokens")
    if output is not None:
        if settings.get("max_output_tokens") is None and context is not None:
            output = min(output, context - 1)
        if output > 0:
            effective["max_output_tokens"] = output
    if response_type in {None, "chat_completions"} and not settings.get("output_limit_parameter"):
        parameters = catalog.get("supported_parameters", ())
        if "max_tokens" in parameters and "max_completion_tokens" not in parameters:
            effective["output_limit_parameter"] = "max_tokens"
    return effective


def effective_settings(settings: dict, response_type: str | None = None, fallback_limits=None) -> dict:
    limits = {**BUILTIN_FALLBACK_LIMITS, **_mapping(fallback_limits)}
    resolved = _resolve(settings, response_type, limits)
    context = resolved["context_window"]
    if context < 2:
        resolved["max_output_tokens"] = 0
    else:
        resolved["max_output_tokens"] = min(resolved["max_output_tokens"], context - 1)
    return resolved


def effective_catalog(models: dict, response_type: str | None = None) -> dict:
    return {
        name: {"type": "manual", "available": True, **_resolve(settings, response_type)}
        for name, settings in models.items()
    }

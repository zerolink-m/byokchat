import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

import httpx
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, AsyncOpenAI

from byokchat.api.codes import APP_CODES
from byokchat.outbound.urls import OutboundDestinationBlocked, OutboundURLError, guarded_client
from byokchat.providers.catalog import extract_metadata


class ProviderEndpoint(Protocol):
    base_url: str
    auth_key: str | None
    response_type: str
    models: dict


class ProviderError(RuntimeError):
    """A provider failure whose message is safe to show to callers."""

    def __init__(self, message: str | None = None, *, code="PROVIDER_REQUEST_FAILED"):
        self.code = code
        super().__init__(message or APP_CODES[code][2])


PROVIDER_CONNECTION_CODES = (
    "PROVIDER_UNREACHABLE", "PROVIDER_AUTH_FAILED", "PROVIDER_RATE_LIMITED", "PROVIDER_TIMEOUT",
    "PROVIDER_INVALID_RESPONSE", "PROVIDER_REQUEST_REJECTED", "PROVIDER_REQUEST_FAILED",
    "PROVIDER_QUOTA_EXHAUSTED", "PROVIDER_DESTINATION_BLOCKED",
)


def upstream_status_code(status: int) -> str:
    if status in {401, 403}:
        return "PROVIDER_AUTH_FAILED"
    if status == 402:
        return "PROVIDER_QUOTA_EXHAUSTED"
    if status == 429:
        return "PROVIDER_RATE_LIMITED"
    if status in {408, 504}:
        return "PROVIDER_TIMEOUT"
    if status >= 500:
        return "PROVIDER_UNREACHABLE"
    return "PROVIDER_REQUEST_REJECTED"


@asynccontextmanager
async def _client(
    provider: ProviderEndpoint, *, allow_private: bool, timeout: float,
) -> AsyncIterator[AsyncOpenAI]:
    try:
        async with asyncio.timeout(timeout), guarded_client(
            provider.base_url,
            allow_private=allow_private,
            timeout=timeout,
            omit_authorization=provider.auth_key is None,
            max_response_bytes=4 * 1024 * 1024,
        ) as http:
            async with AsyncOpenAI(
                api_key=provider.auth_key or "unused",
                base_url=provider.base_url,
                organization="",
                project="",
                max_retries=0,
                http_client=http,
                timeout=timeout,
            ) as client:
                yield client
    except OutboundDestinationBlocked as exc:
        raise ProviderError(code="PROVIDER_DESTINATION_BLOCKED") from exc
    except OutboundURLError as exc:
        raise ProviderError(str(exc), code="PROVIDER_UNREACHABLE") from exc
    except (APITimeoutError, TimeoutError) as exc:
        raise ProviderError(code="PROVIDER_TIMEOUT") from exc
    except APIStatusError as exc:
        raise ProviderError(f"The provider returned HTTP {exc.status_code}.",
                            code=upstream_status_code(exc.status_code)) from exc
    except (APIConnectionError, httpx.TransportError) as exc:
        raise ProviderError(code="PROVIDER_UNREACHABLE") from exc
    except (APIError, httpx.HTTPError, ValueError) as exc:
        raise ProviderError(code="PROVIDER_INVALID_RESPONSE") from exc


async def discover_models(
    provider: ProviderEndpoint, *, allow_private: bool = False, timeout: float = 60,
) -> dict[str, dict]:
    async with _client(provider, allow_private=allow_private, timeout=timeout) as client:
        page = await client.models.list()
        data = getattr(page, "data", None)
        if not isinstance(data, list):
            raise ProviderError(code="PROVIDER_CATALOG_INVALID")
        models = {}
        for item in data:
            model_id = getattr(item, "id", None)
            if (
                isinstance(model_id, str)
                and 0 < len(model_id) <= 64
                and all(not char.isspace() and ord(char) >= 32 and ord(char) != 127 for char in model_id)
            ):
                models[model_id] = extract_metadata(item.model_dump())
            if len(models) == 5000:
                break
        return models


def _generation_options(provider: ProviderEndpoint, model: str, options: dict) -> dict[str, Any]:
    response_type = provider.response_type
    supported = {
        "chat_completions": {"temperature", "top_p", "presence_penalty", "frequency_penalty", "stop", "seed"},
        "responses": {"temperature", "top_p"},
        "completions": {"temperature", "top_p", "presence_penalty", "frequency_penalty", "stop", "seed"},
    }
    parameters = {
        name: value
        for name, value in options.items()
        if name in supported[response_type] and value is not None
    }
    output_tokens = options.get("max_output_tokens")
    if output_tokens is not None:
        default = {
            "chat_completions": "max_completion_tokens",
            "responses": "max_output_tokens",
            "completions": "max_tokens",
        }[response_type]
        override = provider.models.get(model, {}).get("output_limit_parameter")
        parameter = options.get("output_limit_parameter") or override or default
        accepted = {default, "none"}
        if response_type == "chat_completions":
            accepted.add("max_tokens")
        if parameter not in accepted:
            raise ProviderError(code="PROVIDER_OUTPUT_LIMIT_UNSUPPORTED")
        if parameter != "none":
            parameters[parameter] = output_tokens
    return parameters


async def generate(
    provider: ProviderEndpoint,
    model: str,
    messages: list[dict[str, str]],
    options: dict,
    *,
    allow_private: bool = False,
    timeout: float = 60,
) -> str:
    parameters = _generation_options(provider, model, options)
    async with _client(provider, allow_private=allow_private, timeout=timeout) as client:
        if provider.response_type == "responses":
            result = await client.responses.create(model=model, input=messages, store=False, **parameters)
            output = getattr(result, "output_text", None)
        elif provider.response_type == "completions":
            prompt = "\n\n".join(f"{msg['role']}: {msg['content']}" for msg in messages)
            result = await client.completions.create(model=model, prompt=prompt + "\n\nassistant:", **parameters)
            choices = getattr(result, "choices", None)
            output = getattr(choices[0], "text", None) if choices else None
        else:
            result = await client.chat.completions.create(model=model, messages=messages, **parameters)
            choices = getattr(result, "choices", None)
            message = getattr(choices[0], "message", None) if choices else None
            output = getattr(message, "content", None)
        if not isinstance(output, str) or not output.strip():
            raise ProviderError(code="PROVIDER_EMPTY_RESPONSE")
        return output

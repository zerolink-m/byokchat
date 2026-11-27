from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from byokchat.outbound import urls
from byokchat.providers import client
from byokchat.providers.schemas import ProviderCreate
from byokchat.providers.service import apply_model_settings, merge_catalog


def test_accepts_provider_base_with_custom_path_and_port():
    assert ProviderCreate(base_url="https://example.com:8000/any/path/v1/").base_url == (
        "https://example.com:8000/any/path/v1"
    )


@pytest.mark.parametrize("value", [
    "http://account@example.com/v1", "https://example.com/v1?x=1",
    "https://example.com/v1#x", "https://example.com/v2", "file:///v1",
])
def test_rejects_invalid_provider_base(value):
    with pytest.raises(ValueError):
        ProviderCreate(base_url=value)


def test_catalog_preserves_manual_collisions_and_discovered_configuration():
    entries = {
        "manual": {"type": "manual", "max_output_tokens": 123},
        "old": {"type": "discovered", "context_window": 8192},
    }
    result = merge_catalog(entries, {"manual": {"context_window": 42}, "new": {}})
    assert result == {
        "manual": {"type": "manual", "max_output_tokens": 123},
        "old": {"type": "discovered", "context_window": 8192, "available": False},
        "new": {"type": "discovered", "available": True},
    }
    assert merge_catalog(result, {"old": {}})["old"] == {
        "type": "discovered", "context_window": 8192, "available": True,
    }


def test_catalog_patch_does_not_let_client_manufacture_discovery():
    with pytest.raises(ValueError):
        apply_model_settings({}, {"model": {"type": "discovered"}})


async def test_private_addresses_are_blocked_for_public_requests():
    with pytest.raises(urls.OutboundURLError):
        await urls.validate_url("http://127.0.0.1/v1", provider=True)
    assert await urls.validate_url(
        "http://127.0.0.1/v1", provider=True, allow_private=True,
    ) == "http://127.0.0.1/v1"
    with pytest.raises(urls.OutboundURLError):
        await urls.validate_url("http://169.254.169.254/v1", provider=True, allow_private=True)


async def test_transport_pins_destination_and_preserves_host_and_tls_identity(monkeypatch):
    async def resolve(url, allow_private):
        assert url.host == "example.com"
        assert not allow_private
        return "8.8.8.8"

    async def handle(self, request):
        assert request.url.host == "8.8.8.8"
        assert request.url.port == 8443
        assert request.headers["host"] == "example.com:8443"
        assert request.extensions["sni_hostname"] == "example.com"
        assert "authorization" not in request.headers
        return httpx.Response(302, headers={"location": "https://other.example/image"})

    monkeypatch.setattr(urls, "_resolve", resolve)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    async with urls.guarded_client("https://example.com:8443/image", omit_authorization=True) as http:
        response = await http.get(
            "https://example.com:8443/image", headers={"authorization": "Bearer example"},
        )
        assert response.status_code == 302
        with pytest.raises(urls.OutboundURLError):
            await http.get("https://other.example/image")


async def test_provider_transport_stops_reading_oversize_response(monkeypatch):
    class UpstreamStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"1234"
            yield b"5678"
            pytest.fail("The transport should stop reading the upstream response.")

    async def handle(self, request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, stream=UpstreamStream())

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    async with urls.guarded_client("http://8.8.8.8/v1", max_response_bytes=5) as http:
        with pytest.raises(urls.OutboundURLError, match="too large"):
            await http.get("http://8.8.8.8/v1")


@pytest.mark.parametrize(("response_type", "path", "body", "token_key", "response"), [
    ("chat_completions", "/host/v1/chat/completions", "messages", "max_completion_tokens",
     {"choices": [{"message": {"role": "assistant", "content": "Hi"}}]}),
    ("responses", "/host/v1/responses", "input", "max_output_tokens",
     {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Hi"}]}]}),
    ("completions", "/host/v1/completions", "prompt", "max_tokens",
     {"choices": [{"text": "Hi"}]}),
])
async def test_generation_adapters(monkeypatch, response_type, path, body, token_key, response):
    import json

    async def handler(request):
        assert request.url.path == path
        assert request.headers["authorization"] == "Bearer example"
        payload = json.loads(request.content)
        assert body in payload
        assert payload[token_key] == 128
        return httpx.Response(200, json=response)

    @asynccontextmanager
    async def fake_client(*args, **kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            yield http

    monkeypatch.setattr(client, "guarded_client", fake_client)
    provider = SimpleNamespace(
        base_url="https://example.com/host/v1", auth_key="example",
        response_type=response_type, models={},
    )
    assert await client.generate(
        provider, "model", [{"role": "user", "content": "hello"}], {"max_output_tokens": 128},
    ) == "Hi"


@pytest.mark.parametrize(("status", "code"), [
    (401, "PROVIDER_AUTH_FAILED"), (402, "PROVIDER_QUOTA_EXHAUSTED"),
    (429, "PROVIDER_RATE_LIMITED"), (504, "PROVIDER_TIMEOUT"),
])
async def test_provider_error_does_not_expose_upstream_response(monkeypatch, status, code):
    @asynccontextmanager
    async def fake_client(*args, **kwargs):
        handler = lambda req: httpx.Response(status, json={"error": {"message": "sensitive-key"}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            yield http

    monkeypatch.setattr(client, "guarded_client", fake_client)
    provider = SimpleNamespace(base_url="https://example.com/v1", auth_key="sensitive-key",
                               response_type="chat_completions", models={})
    with pytest.raises(client.ProviderError) as err:
        await client.discover_models(provider)
    assert str(err.value) == f"The provider returned HTTP {status}."
    assert err.value.code == code

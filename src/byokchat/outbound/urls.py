import asyncio
import ipaddress
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx


class OutboundURLError(ValueError):
    """The target is invalid, unsafe or does not resolve."""


class OutboundDestinationBlocked(OutboundURLError):
    """The resolved destination does not pass the network policy."""


def normalize_url(value: str, *, provider: bool = False) -> str:
    if not value or "\\" in value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise OutboundURLError("Expected an absolute HTTP or HTTPS URL.")
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError) as exc:
        raise OutboundURLError("Expected an absolute HTTP or HTTPS URL.") from exc
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or "@" in value.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0]
        or "%" in url.host
        or "#" in value
        or (url.port is not None and not 1 <= url.port <= 65535)
    ):
        raise OutboundURLError("Expected an HTTP or HTTPS URL without credentials or fragments.")
    if provider:
        path = url.raw_path.split(b"?", 1)[0].rstrip(b"/")
        if "?" in value or not path.endswith(b"/v1"):
            raise OutboundURLError("Provider URLs must end in /v1 and have no query parameters.")
        return str(url).rstrip("/")
    return str(url)


def _allowed(address: str, allow_private: bool) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_multicast or ip.is_unspecified or ip.is_link_local:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and any(ip in subnet for subnet in _TRANSITION_V6):
        return False
    if ip.is_global and not ip.is_reserved:
        return True
    if not allow_private:
        return False
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in subnet for subnet in _PRIVATE_V4)
    return ip in _PRIVATE_V6


_PRIVATE_V4 = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_PRIVATE_V6 = ipaddress.ip_network("fc00::/7")
_TRANSITION_V6 = tuple(map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")))


async def _resolve(url: httpx.URL, allow_private: bool) -> str:
    host = url.raw_host.decode("ascii")
    port = url.port or (443 if url.scheme == "https" else 80)
    try:
        async with asyncio.timeout(10):
            addresses = await asyncio.get_running_loop().getaddrinfo(
                host, port, type=socket.SOCK_STREAM,
            )
    except (OSError, TimeoutError) as exc:
        raise OutboundURLError("The destination could not be resolved.") from exc
    unique = list(dict.fromkeys(address[4][0] for address in addresses))
    if not unique or any(not _allowed(address, allow_private) for address in unique):
        raise OutboundDestinationBlocked("The destination is outside the allowed network.")
    # A client and its connection pool are reserved for one origin.
    return next((address for address in unique if ":" not in address), unique[0])


async def validate_url(value: str, *, allow_private: bool = False, provider: bool = False) -> str:
    normalized = normalize_url(value, provider=provider)
    await _resolve(httpx.URL(normalized), allow_private)
    return normalized


def _origin(url: httpx.URL) -> tuple[str, bytes, int | None]:
    return url.scheme, url.raw_host, url.port


class _LimitedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, limit: int) -> None:
        self._stream = stream
        self._limit = limit

    async def __aiter__(self) -> AsyncIterator[bytes]:
        received = 0
        async for part in self._stream:
            received += len(part)
            if received > self._limit:
                raise OutboundURLError("The upstream response is too large.")
            yield part

    async def aclose(self) -> None:
        await self._stream.aclose()


class _PinnedTransport(httpx.AsyncBaseTransport):
    def __init__(
        self, url: httpx.URL, address: str, *, omit_authorization: bool, max_response_bytes: int | None,
    ) -> None:
        self._url = url
        self._address = address
        self._transport = httpx.AsyncHTTPTransport(trust_env=False)
        self._omit_authorization = omit_authorization
        self._max_response_bytes = max_response_bytes

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if _origin(request.url) != _origin(self._url):
            raise OutboundURLError("The destination changed during the request.")
        headers = httpx.Headers(request.headers)
        headers["host"] = self._url.netloc.decode("ascii")
        if self._omit_authorization:
            headers.pop("authorization", None)
        if self._max_response_bytes is not None:
            headers["accept-encoding"] = "identity"
        extensions = dict(request.extensions)
        # HTTP Core uses this to verify TLS against the original host while dialing the vetted IP.
        extensions["sni_hostname"] = self._url.raw_host.decode("ascii")
        pinned_request = httpx.Request(
            request.method,
            request.url.copy_with(host=self._address),
            headers=headers,
            stream=request.stream,
            extensions=extensions,
        )
        response = await self._transport.handle_async_request(pinned_request)
        if self._max_response_bytes is not None:
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                await response.aclose()
                raise OutboundURLError("The upstream returned an unsupported content encoding.")
            response.stream = _LimitedStream(response.stream, self._max_response_bytes)
        return response

    async def aclose(self) -> None:
        await self._transport.aclose()


@asynccontextmanager
async def guarded_client(
    value: str,
    *,
    allow_private: bool = False,
    timeout: float = 15,
    omit_authorization: bool = False,
    max_response_bytes: int | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    url = httpx.URL(normalize_url(value))
    address = await _resolve(url, allow_private)
    transport = _PinnedTransport(
        url, address, omit_authorization=omit_authorization, max_response_bytes=max_response_bytes,
    )
    async with httpx.AsyncClient(
        transport=transport, follow_redirects=False, trust_env=False, timeout=timeout,
    ) as client:
        yield client

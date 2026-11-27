import asyncio

import httpx

from byokchat.outbound.urls import OutboundURLError, guarded_client

_MAX_AVATAR_BYTES = 2 * 1024 * 1024
AVATAR_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif"})


class AvatarUnavailable(Exception):
    pass


def _image_matches(content: bytes, mime_type: str) -> bool:
    if mime_type == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff")
    if mime_type == "image/gif":
        return content.startswith((b"GIF87a", b"GIF89a"))
    if mime_type == "image/webp":
        return content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    return content[4:12] in {b"ftypavif", b"ftypavis"}


async def fetch_avatar(url: str) -> tuple[str, bytes]:
    try:
        async with asyncio.timeout(20), guarded_client(url, allow_private=False) as client:
            async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                response.raise_for_status()
                mime_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                encoding = response.headers.get("content-encoding", "identity").strip().lower()
                if mime_type not in AVATAR_TYPES or encoding != "identity":
                    raise AvatarUnavailable

                image = bytearray()
                async for chunk in response.aiter_raw():
                    if len(image) + len(chunk) > _MAX_AVATAR_BYTES:
                        raise AvatarUnavailable
                    image.extend(chunk)
    except (OutboundURLError, httpx.HTTPError, TimeoutError) as exc:
        raise AvatarUnavailable from exc
    content = bytes(image)
    if not _image_matches(content, mime_type):
        raise AvatarUnavailable
    return mime_type, content

import os
import secrets
import struct
import tempfile
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from byokchat.db.base import unix_now


MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
IMAGE_FORMATS = {
    "PNG": ("image/png", "png"),
    "JPEG": ("image/jpeg", "jpg"),
    "GIF": ("image/gif", "gif"),
    "WEBP": ("image/webp", "webp"),
    "AVIF": ("image/avif", "avif"),
}
IMAGE_MEDIA_TYPES = frozenset(media for media, _ in IMAGE_FORMATS.values())


class InvalidImage(ValueError):
    pass


class UploadNameCollision(Exception):
    pass


def image_extension(content: bytes, declared_type: str) -> str:
    try:
        with Image.open(BytesIO(content), formats=list(IMAGE_FORMATS)) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise InvalidImage("Image dimensions are too large.")
            mime, extension = IMAGE_FORMATS[image.format]
            if declared_type not in {mime, "application/octet-stream", ""}:
                raise InvalidImage("The declared content type does not match the image.")
            image.verify()
            return extension
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, SyntaxError,
            ValueError, EOFError, IndexError, OverflowError, struct.error) as exc:
        raise InvalidImage() from exc


def store_image(storage: Path, user_id: int, extension: str, content: bytes) -> str:
    # Publish the complete file atomically. A repeated name never overwrites an upload.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=storage, prefix=".upload-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
        stamp = unix_now()
        first = secrets.randbelow(10)
        for offset in range(10):
            filename = f"{user_id}-{stamp}-{(first + offset) % 10}.{extension}"
            try:
                os.link(temporary, storage / filename)
            except FileExistsError:
                continue
            return filename
        raise UploadNameCollision()
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

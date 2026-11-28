import asyncio

from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.fastapi import ResponseSpec
from pydantic import BaseModel, HttpUrl
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from byokchat.api.responses import application_errors, bearer_errors
from byokchat.files.storage import (
    IMAGE_MEDIA_TYPES, MAX_IMAGE_BYTES, InvalidImage, UploadNameCollision, image_extension, store_image,
)


class UploadTooLarge(MultiPartException):
    pass


class UploadData(BaseModel):
    url: HttpUrl


class UploadPolicy(Policy):
    def authorize(self, ctx):
        return ctx.principal is not None


def media_type(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


async def limited_stream(request, limit):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise UploadTooLarge("The upload exceeds the size limit.")
        yield chunk


async def read_upload(request, content_type):
    if content_type != "multipart/form-data":
        body = bytearray()
        async for chunk in limited_stream(request, MAX_IMAGE_BYTES):
            body.extend(chunk)
        return bytes(body), content_type

    # Allow some space for MIME boundaries and headers, then check the file's own size.
    form = await MultiPartParser(
        request.headers, limited_stream(request, MAX_IMAGE_BYTES + 64 * 1024),
        max_files=1, max_fields=0,
    ).parse()
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise InvalidImage()
        content = await file.read(MAX_IMAGE_BYTES + 1)
        if len(content) > MAX_IMAGE_BYTES:
            raise UploadTooLarge("The file exceeds the size limit.")
        return content, media_type(file.content_type)
    finally:
        await form.close()


def document_request_body(schema: dict) -> None:
    binary = {"type": "string", "format": "binary"}
    schema["paths"]["/files/upload"]["put"]["requestBody"] = {
        "required": True,
        "description": "One image, at most 2 MiB.",
        "content": {
            "multipart/form-data": {"schema": {
                "type": "object", "required": ["file"], "properties": {"file": binary},
            }},
            **{mime: {"schema": binary} for mime in sorted(IMAGE_MEDIA_TYPES)},
        },
    }


def register(api):
    @api.action(
        "PUT", "/files/upload", policy=UploadPolicy(), summary="Upload a public image",
        description="Send one image up to 2 MiB as a multipart field named file or as raw image bytes.",
        responses={
            "uploaded": ResponseSpec("CREATED", "The public URL of the saved image.", UploadData),
            "unsupported": ResponseSpec("UNSUPPORTED_MEDIA_TYPE", "Expected multipart/form-data or a supported image type."),
            **bearer_errors(),
            **application_errors("UPLOAD_TOO_LARGE", "UPLOAD_INVALID_IMAGE",
                                 "UPLOAD_NAME_COLLISION", "UPLOAD_STORAGE_FAILED"),
        },
    )
    async def upload(ctx):
        content_type = media_type(ctx.request.headers.get("content-type"))
        if content_type != "multipart/form-data" and content_type not in IMAGE_MEDIA_TYPES:
            raise CursedError(ctx.codes.UNSUPPORTED_MEDIA_TYPE)
        settings = ctx.request.app.state.settings
        try:
            content, declared_type = await read_upload(ctx.request, content_type)
            extension = await asyncio.to_thread(image_extension, content, declared_type)
            filename = await asyncio.to_thread(store_image, settings.static_content_storage, ctx.principal.id,
                                               extension, content)
        except UploadTooLarge as exc:
            raise CursedError(ctx.codes.UPLOAD_TOO_LARGE) from exc
        except (InvalidImage, MultiPartException) as exc:
            raise CursedError(ctx.codes.UPLOAD_INVALID_IMAGE) from exc
        except UploadNameCollision as exc:
            raise CursedError(ctx.codes.UPLOAD_NAME_COLLISION) from exc
        except OSError as exc:
            raise CursedError(ctx.codes.UPLOAD_STORAGE_FAILED) from exc
        return ctx.respond("uploaded", data={"url": f"{settings.public_static_content_address}{filename}"})

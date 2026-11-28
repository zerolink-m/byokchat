import re
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
from PIL import Image
from cursedapi import CursedError
from cursedapi.fastapi import CursedAPI
from fastapi import Request

from byokchat.api.codes import register_application_codes
from byokchat.files import routes, storage


PUBLIC = "https://example.test/static/user/"
AUTH = {"Authorization": "Bearer example"}


@pytest.fixture
async def upload_api(tmp_path, monkeypatch):
    async def principal(request: Request):
        if request.headers.get("authorization") != AUTH["Authorization"]:
            raise CursedError(api.codes.TOKEN_MISSING)
        return SimpleNamespace(id=17)

    monkeypatch.setattr(storage, "unix_now", lambda: 1_700_000_000)
    monkeypatch.setattr(storage.secrets, "randbelow", lambda bound: 0)
    api = CursedAPI(principal=principal)
    register_application_codes(api)
    api.app.state.settings = SimpleNamespace(
        public_static_content_address=PUBLIC, static_content_storage=tmp_path,
    )
    routes.register(api)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as client:
        yield client, tmp_path


def sample_png():
    with BytesIO() as stream:
        Image.new("RGB", (3, 3), color="blue").save(stream, format="PNG")
        return stream.getvalue()


async def test_upload_saves_raw_and_multipart_without_overwriting(upload_api):
    client, path = upload_api
    image = sample_png()
    endpoint = "/files/upload"
    raw = await client.put(endpoint, headers={**AUTH, "Content-Type": "image/png"}, content=image)
    multi = await client.put(endpoint, headers=AUTH, files={"file": ("ignored.txt", image, "image/png")})
    assert raw.status_code == multi.status_code == 201, (raw.text, multi.text)
    public_urls = [item.json()["data"]["url"] for item in (raw, multi)]
    assert public_urls[0] != public_urls[1]
    for url in public_urls:
        assert re.fullmatch(re.escape(PUBLIC) + r"17-1700000000-[0-9]\.png", url)
        filename = urlsplit(url).path.rsplit("/", 1)[-1]
        assert (path / filename).read_bytes() == image
    assert sorted(file.name for file in path.iterdir()) == ["17-1700000000-0.png", "17-1700000000-1.png"]


async def test_upload_rejects_untrusted_media_and_oversize_files(upload_api):
    client, path = upload_api
    endpoint = "/files/upload"
    no_auth = await client.put(endpoint, headers={"Content-Type": "image/png"}, content=sample_png())
    assert no_auth.status_code == 401
    for data, mime, status, code in [
        (b"<svg/>", "image/svg+xml", 415, None),
        (b"\x89PNG\r\n\x1a\n<html>fake</html>", "image/png", 422, "428"),
        (sample_png(), "image/jpeg", 422, "428"),
        (b"x" * (storage.MAX_IMAGE_BYTES + 1), "image/png", 413, "427"),
    ]:
        response = await client.put(endpoint, headers={**AUTH, "Content-Type": mime}, content=data)
        assert response.status_code == status, response.text
        if code:
            assert response.json()["code"] == code
    multi = await client.put(endpoint, headers=AUTH, files={
        "file": ("oversize.png", b"x" * (storage.MAX_IMAGE_BYTES + 1), "image/png"),
    })
    assert multi.status_code == 413 and multi.json()["code"] == "427"
    assert not list(path.iterdir())

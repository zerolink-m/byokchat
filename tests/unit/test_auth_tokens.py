import time

import jwt
import pytest
from starlette.datastructures import Headers

from byokchat.auth.passwords import hash_password, verify_password
from byokchat.auth.tokens import AuthFailure, decode_token, encode_token, extract_bearer


SECRET = "test-secret-with-at-least-32-bytes"


def test_access_and_refresh_are_distinct():
    now = int(time.time())
    access = encode_token(SECRET, "access", 2, 7, now)
    refresh = encode_token(SECRET, "refresh", 2, 7, now)
    access_payload = jwt.decode(access, SECRET, algorithms=["HS256"])
    refresh_payload = jwt.decode(refresh, SECRET, algorithms=["HS256"])

    assert access_payload["exp"] - access_payload["iat"] == 3600
    assert "exp" not in refresh_payload
    assert decode_token(access, SECRET, "access").user_id == 7
    assert decode_token(refresh, SECRET, "refresh").session_id == 2
    with pytest.raises(AuthFailure):
        decode_token(refresh, SECRET, "access")
    with pytest.raises(AuthFailure):
        decode_token(access, SECRET, "refresh")


def test_expired_access_and_ambiguous_authorization_are_rejected():
    expired = encode_token(SECRET, "access", 1, 1, int(time.time()) - 3700)
    with pytest.raises(AuthFailure) as result:
        decode_token(expired, SECRET, "access")
    assert result.value.code == "TOKEN_EXPIRED"

    with pytest.raises(AuthFailure):
        extract_bearer(Headers(raw=[(b"authorization", b"Bearer token"), (b"authorization", b"Bearer second")]))


async def test_argon2id_password_is_salted_and_verifiable():
    password = "example with unicode Я"
    first = await hash_password(password)
    second = await hash_password(password)
    assert first.startswith("$argon2id$")
    assert first != second
    assert await verify_password(password, first)
    assert not await verify_password("some other password", first)
    assert not await verify_password(password, None)

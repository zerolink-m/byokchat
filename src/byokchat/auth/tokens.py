from dataclasses import dataclass
from typing import Literal

import jwt


TokenType = Literal["access", "refresh"]
_ALGORITHM = "HS256"


class AuthFailure(Exception):
    def __init__(self, code: str = "TOKEN_ERROR", message: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TokenClaims:
    session_id: int
    user_id: int


def extract_bearer(headers) -> str:
    values = headers.getlist("authorization")
    if not values:
        raise AuthFailure("TOKEN_MISSING")
    items = values[0].split() if len(values) == 1 else []
    if len(items) != 2 or items[0].lower() != "bearer" or len(items[1]) > 4096:
        raise AuthFailure()
    return items[1]


def encode_token(
    secret: str, token_type: TokenType, session_id: int, user_id: int,
    issued_at: int, access_ttl: int = 3600,
) -> str:
    payload = {
        "type": token_type, "session_id": session_id, "user_id": user_id, "iat": issued_at,
    }
    if token_type == "access":
        payload["exp"] = issued_at + access_ttl
    return jwt.encode(payload, secret, algorithm=_ALGORITHM)


def decode_token(raw: str, secret: str, token_type: TokenType) -> TokenClaims:
    required = ["type", "session_id", "user_id", "iat"]
    if token_type == "access":
        required.append("exp")
    try:
        payload = jwt.decode(raw, secret, algorithms=[_ALGORITHM], options={"require": required})
    except jwt.ExpiredSignatureError as exc:
        raise AuthFailure("TOKEN_EXPIRED") from exc
    except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError) as exc:
        raise AuthFailure() from exc

    if payload["type"] != token_type or (token_type == "refresh" and "exp" in payload):
        raise AuthFailure()
    for key in ("session_id", "user_id", "iat"):
        if type(payload[key]) is not int or not 0 < payload[key] < 2**64:
            raise AuthFailure()
    if token_type == "access" and (
        type(payload["exp"]) is not int or payload["exp"] <= payload["iat"]
    ):
        raise AuthFailure()
    return TokenClaims(payload["session_id"], payload["user_id"])

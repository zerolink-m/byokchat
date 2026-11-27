from cursedapi.fastapi import ResponseSpec
from pydantic import BaseModel, ConfigDict


class EmptyData(BaseModel):
    model_config = ConfigDict(extra="forbid")


def bearer_errors(token: str = "access") -> dict[str, ResponseSpec]:
    return {
        "missing_token": ResponseSpec("TOKEN_MISSING", f"No {token} token was supplied."),
        "invalid_token": ResponseSpec("TOKEN_ERROR", f"The {token} token is invalid or was revoked."),
        "expired_token": ResponseSpec("TOKEN_EXPIRED", "The token or its session has expired."),
    }

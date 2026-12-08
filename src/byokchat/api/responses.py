from cursedapi.fastapi import ResponseSpec
from pydantic import BaseModel, ConfigDict

from byokchat.api.codes import APP_CODES


class EmptyData(BaseModel):
    model_config = ConfigDict(extra="forbid")


def application_errors(*names: str, schema: type[BaseModel] | None = None) -> dict[str, ResponseSpec]:
    return {name: ResponseSpec(name, APP_CODES[name][2], schema) for name in names}


def bearer_errors(token: str = "access") -> dict[str, ResponseSpec]:
    return {
        "missing_token": ResponseSpec("TOKEN_MISSING", f"No {token} token was supplied."),
        "invalid_token": ResponseSpec("TOKEN_ERROR", f"The {token} token is invalid."),
        "expired_token": ResponseSpec("TOKEN_EXPIRED", "The token has expired."),
        **application_errors("SESSION_INVALIDATED", "SESSION_IDLE_EXPIRED"),
    }


def document_crud_errors(api, resource, *, bearer: bool = False, **operations: tuple[str, ...]) -> None:
    # cursedapi 0.2 has no public argument for attaching named responses to generated CRUD.
    for methods in api._paths.values():
        for entry in methods.values():
            if entry.resource is resource:
                if bearer:
                    entry.responses.update(bearer_errors())
                entry.responses.update(application_errors(*operations.get(entry.operation, ())))

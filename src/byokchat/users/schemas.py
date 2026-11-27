from typing import Literal

from pydantic import BaseModel, EmailStr, field_validator

from byokchat.auth.schemas import Credentials


class UserRead(BaseModel):
    id: int
    email: EmailStr
    role: Literal["admin", "user"]
    added_at: int
    updated_at: int


class UserCreate(Credentials):
    role: Literal["admin", "user"] = "user"


class UserPatch(BaseModel):
    email: EmailStr | None = None
    role: Literal["admin", "user"] | None = None

    @field_validator("email", "role")
    @classmethod
    def not_null(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("Must not be null.")
        return value

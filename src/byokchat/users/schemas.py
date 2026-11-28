from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, StrictBool, field_validator

from byokchat.auth.schemas import Credentials


class UserRead(BaseModel):
    id: int
    email: EmailStr
    role: Literal["admin", "user"]
    nsfw_mode: bool
    added_at: int
    updated_at: int


class UserCreate(Credentials):
    role: Literal["admin", "user"] = "user"
    nsfw_mode: StrictBool = False


class UserPatch(BaseModel):
    email: EmailStr | None = None
    role: Literal["admin", "user"] | None = None
    nsfw_mode: StrictBool | None = None

    @field_validator("email", "role", "nsfw_mode")
    @classmethod
    def not_null(cls, value):
        if value is None:
            raise ValueError("Must not be null.")
        return value


class UserSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nsfw_mode: StrictBool

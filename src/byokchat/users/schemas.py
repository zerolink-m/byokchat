from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, StrictBool, StringConstraints, field_validator, model_validator

from byokchat.auth.schemas import Credentials


AccountPrompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


class UserRead(BaseModel):
    id: int
    email: EmailStr
    role: Literal["admin", "user"]
    nsfw_mode: bool
    prompt: str | None
    added_at: int
    updated_at: int


class UserCreate(Credentials):
    role: Literal["admin", "user"] = "user"
    nsfw_mode: StrictBool = False
    prompt: AccountPrompt | None = None


class UserPatch(BaseModel):
    email: EmailStr | None = None
    role: Literal["admin", "user"] | None = None
    nsfw_mode: StrictBool | None = None
    prompt: AccountPrompt | None = None

    @field_validator("email", "role", "nsfw_mode")
    @classmethod
    def not_null(cls, value):
        if value is None:
            raise ValueError("Must not be null.")
        return value


class UserSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nsfw_mode: StrictBool | None = None
    prompt: AccountPrompt | None = None

    @field_validator("nsfw_mode")
    @classmethod
    def reject_null_mode(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("Must not be null.")
        return value

    @model_validator(mode="after")
    def require_setting(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Supply at least one account preference.")
        return self

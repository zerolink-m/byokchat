from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictBool, StringConstraints, field_validator, model_validator

from byokchat.auth.schemas import Credentials
from byokchat.generation.prompt_rules import PromptRule


AccountPrompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


class UserRead(BaseModel):
    id: int
    email: EmailStr
    role: Literal["admin", "user"]
    nsfw_mode: bool
    prompt: str | None
    prompt_rules_version: int
    prompt_rules_default: bool
    prompt_rule_overrides: dict[PromptRule, bool]
    prompt_rules: dict[PromptRule, bool]
    added_at: int
    updated_at: int


class UserCreate(Credentials):
    role: Literal["admin", "user"] = "user"
    nsfw_mode: StrictBool = False
    prompt: AccountPrompt | None = None
    prompt_rules_default: StrictBool = True
    prompt_rule_overrides: dict[PromptRule, StrictBool] = Field(default_factory=dict)


class UserPreferencesPatch(BaseModel):
    nsfw_mode: StrictBool | None = None
    prompt: AccountPrompt | None = None
    prompt_rules_default: StrictBool | None = Field(
        default=None, description="Set the inherited value for all rules and clear previous overrides."
    )
    prompt_rule_overrides: dict[PromptRule, StrictBool | None] | None = Field(
        default=None, description="Patch individual rules. Set an entry to null to restore inheritance."
    )

    @field_validator("nsfw_mode", "prompt_rules_default", "prompt_rule_overrides")
    @classmethod
    def not_null(cls, value):
        if value is None:
            raise ValueError("Must not be null.")
        return value


class UserPatch(UserPreferencesPatch):
    email: EmailStr | None = None
    role: Literal["admin", "user"] | None = None

    @field_validator("email", "role")
    @classmethod
    def reject_null_crud(cls, value):
        if value is None:
            raise ValueError("Must not be null.")
        return value


class UserSettingsUpdate(UserPreferencesPatch):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def require_setting(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Supply at least one account preference.")
        return self

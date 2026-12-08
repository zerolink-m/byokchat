from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from byokchat.generation.schemas import PromptText


TemplateName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class PromptTemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TemplateName
    text: PromptText


class PromptTemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TemplateName | None = None
    text: PromptText | None = None

    @field_validator("name", "text")
    @classmethod
    def reject_null(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("Must not be null.")
        return value


class PromptTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    name: str
    text: str
    added_at: int
    updated_at: int

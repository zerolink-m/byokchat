from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


PromptText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16_000)]


class GenerationOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: int = Field(gt=0, le=2**64 - 1)
    model: str = Field(min_length=1, max_length=64)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    prompt: PromptText | None = Field(default=None, description="System instructions for this generation only.")


class SendMessage(GenerationOptions):
    content: str = Field(min_length=1, max_length=16383)

    @field_validator("content")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message cannot be blank")
        return value

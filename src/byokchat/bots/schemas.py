from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_serializer, model_validator

BotName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
BotText = Annotated[str, Field(max_length=16_000)]
Greeting = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16_000)]
AvatarURL = Annotated[str, StringConstraints(min_length=1, max_length=2048)]
Visibility = Literal["private", "public"]


class GenerationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    top_p: Annotated[float, Field(gt=0, le=1)] | None = None
    max_output_tokens: Annotated[int, Field(gt=0)] | None = None


class BotCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: BotName
    description: BotText
    greeting: Greeting
    system_prompt: BotText | None = None
    avatar_url: AvatarURL | None = None
    visibility: Visibility = "private"
    generation_settings: GenerationSettings | None = None


class BotUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: BotName | None = None
    description: BotText | None = None
    greeting: Greeting | None = None
    system_prompt: BotText | None = None
    avatar_url: AvatarURL | None = None
    visibility: Visibility | None = None
    generation_settings: GenerationSettings | None = None

    @model_validator(mode="after")
    def reject_null_required_fields(self) -> Self:
        for name in self.model_fields_set & {"name", "description", "greeting", "visibility"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class BotSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    name: str
    description: str
    avatar_url: str | None
    visibility: Visibility

    @field_serializer("avatar_url")
    def serialize_avatar_url(self, source: str | None) -> str | None:
        return f"/v1/bots/{self.id}/avatar" if source is not None else None


class BotRead(BotSummary):
    avatar_source_url: str | None = Field(
        validation_alias="avatar_url", description="Original URL, visible to the bot owner and administrators.",
    )
    system_prompt: str | None
    greeting: str
    generation_settings: GenerationSettings | None
    added_at: int
    updated_at: int

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bot_id: Annotated[int, Field(gt=0, le=2**64 - 1)]


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nsfw_mode: StrictBool


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    bot_id: int | None
    nsfw_mode: bool
    model: str | None
    provider_id: int | None
    added_at: int
    updated_at: int


class ConversationRead(ConversationSummary):
    system_prompt: str | None
    memory: str

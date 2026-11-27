from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bot_id: Annotated[int, Field(gt=0, le=2**64 - 1)]


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    bot_id: int | None
    model: str | None
    provider_id: int | None
    added_at: int
    updated_at: int


class ConversationRead(ConversationSummary):
    system_prompt: str | None
    memory: str

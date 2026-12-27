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
    analysis_status: str
    analysis_explanation_status: str
    analysis_explanations_available: bool
    analysis_result: dict | None
    analysis_analyzed: bool
    analysis_is_current: bool
    analysis_source_revision: int
    analysis_analyzed_revision: int | None
    analysis_config_version: int | None
    analysis_last_message_id: int | None
    analysis_completed_at: int | None
    analysis_error: str | None
    analysis_attempts: int
    analysis_lease_until: int | None
    real_nsfw: bool


class ConversationRead(ConversationSummary):
    system_prompt: str | None
    memory: str

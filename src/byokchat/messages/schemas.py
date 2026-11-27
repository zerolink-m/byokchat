from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class MessageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: Annotated[str, Field(min_length=1, max_length=16_000)]


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    reply_to_id: int | None
    variant_group_id: int | None
    position: int
    role: Literal["user", "assistant"]
    kind: Literal["text", "greeting", "generation_error"]
    content: str
    error_code: Annotated[str, Field(pattern=r"^[0-9]{3}$")] | None = None
    is_current: bool
    added_at: int
    updated_at: int


class MessageVariants(BaseModel):
    main_message: MessageRead | None
    alternatives: list[MessageRead]

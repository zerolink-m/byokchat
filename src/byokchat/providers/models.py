from sqlalchemy import CheckConstraint, Enum, ForeignKey, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import Base, ID, TimestampMixin, UNIX_TIME


class Provider(TimestampMixin, Base):
    __tablename__ = "providers"
    __table_args__ = (
        Index("ix_providers_user", "user_id", "id"),
        CheckConstraint("UPPER(JSON_TYPE(models)) = 'OBJECT'", name="ck_providers_models_object"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ID, ForeignKey("users.id", ondelete="CASCADE"),
    )
    base_url: Mapped[str] = mapped_column(String(255))
    api_type: Mapped[str] = mapped_column(
        Enum("openai_compatible_api", name="provider_api_type"), default="openai_compatible_api",
        server_default="openai_compatible_api",
    )
    auth_key: Mapped[str | None] = mapped_column(String(512))
    response_type: Mapped[str] = mapped_column(
        Enum("chat_completions", "responses", "completions", name="provider_response_type"),
        default="chat_completions", server_default="chat_completions",
    )
    models: Mapped[dict] = mapped_column(JSON, default=dict)
    models_synced_at: Mapped[int | None] = mapped_column(UNIX_TIME)

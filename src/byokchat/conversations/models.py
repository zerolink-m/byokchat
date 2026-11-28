from sqlalchemy import Boolean, ForeignKey, Index, JSON, String, Text, false
from sqlalchemy.dialects.mysql import VARCHAR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from byokchat.bots.models import Bot
from byokchat.db.base import Base, ID, TimestampMixin


class Conversation(TimestampMixin, Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_user", "user_id", "id"),)

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    nsfw_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    bot_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("bots.id", ondelete="SET NULL"),
    )
    system_prompt: Mapped[str | None] = mapped_column(Text)
    memory: Mapped[str] = mapped_column(Text, default="")
    memory_through_id: Mapped[int | None] = mapped_column(ID)
    generation_settings_snapshot: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    model: Mapped[str | None] = mapped_column(
        String(64).with_variant(VARCHAR(64, collation="utf8mb4_0900_bin"), "mysql"),
    )
    provider_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("providers.id", ondelete="SET NULL"),
    )
    bot: Mapped[Bot | None] = relationship(lazy="raise")

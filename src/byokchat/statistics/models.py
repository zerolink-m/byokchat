from sqlalchemy import CheckConstraint, Index, JSON, LargeBinary, String
from sqlalchemy.dialects.mysql import VARBINARY
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import Base, ID, UNIX_TIME, unix_now


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_usage_events_positive_amount"),
        Index("ix_usage_events_type_time", "event_type", "created_at"),
        Index("ix_usage_events_bot_time_type", "bot_id", "created_at", "event_type"),
        Index("ix_usage_events_time_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    created_at: Mapped[int] = mapped_column(UNIX_TIME, default=unix_now)
    event_type: Mapped[str] = mapped_column(String(48))
    user_id: Mapped[int | None] = mapped_column(ID)
    bot_id: Mapped[int | None] = mapped_column(ID)
    conversation_id: Mapped[int | None] = mapped_column(ID)
    message_id: Mapped[int | None] = mapped_column(ID)
    amount: Mapped[int] = mapped_column(ID, default=1, server_default="1")
    event_key: Mapped[bytes] = mapped_column(LargeBinary(160).with_variant(VARBINARY(160), "mysql"), unique=True)
    details: Mapped[dict | None] = mapped_column("metadata", JSON(none_as_null=True))

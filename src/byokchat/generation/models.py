from sqlalchemy import Computed, ForeignKey, Index, LargeBinary, SmallInteger, String, UniqueConstraint
from sqlalchemy.dialects.mysql import BINARY, VARBINARY
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import Base, ID, UNIX_TIME, TimestampMixin


class GenerationRequest(TimestampMixin, Base):
    __tablename__ = "generation_requests"
    __table_args__ = (
        UniqueConstraint("conversation_id", "idempotency_key", name="uq_generation_request"),
        UniqueConstraint("conversation_id", "active_slot", name="uq_generation_active"),
        Index("ix_generation_lease", "state", "lease_until"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        ID, ForeignKey("conversations.id", ondelete="CASCADE")
    )
    idempotency_key: Mapped[bytes] = mapped_column(
        LargeBinary(128).with_variant(VARBINARY(128), "mysql")
    )
    request_hash: Mapped[bytes] = mapped_column(LargeBinary(32).with_variant(BINARY(32), "mysql"))
    state: Mapped[str] = mapped_column(String(16))
    active_slot: Mapped[int | None] = mapped_column(
        SmallInteger, Computed("CASE WHEN state = 'running' THEN 1 ELSE NULL END", persisted=True)
    )
    user_message_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("messages.id", ondelete="SET NULL")
    )
    response_message_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("messages.id", ondelete="SET NULL")
    )
    lease_until: Mapped[int | None] = mapped_column(UNIX_TIME)

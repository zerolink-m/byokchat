from sqlalchemy import Boolean, Enum, ForeignKey, Index, String, Text, case, func, true
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from byokchat.conversations.models import Conversation
from byokchat.db.base import Base, ID, TimestampMixin


class Message(TimestampMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_history", "conversation_id", "id"),
        Index("ix_messages_context", "conversation_id", "is_current", "id"),
        Index("ix_messages_variant_group", "conversation_id", "variant_group_id"),
        Index("ix_messages_kind", "conversation_id", "kind", "id"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        ID, ForeignKey("conversations.id", ondelete="CASCADE"),
    )
    reply_to_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("messages.id", ondelete="SET NULL"),
    )
    variant_group_id: Mapped[int | None] = mapped_column(ID)
    role: Mapped[str] = mapped_column(Enum("user", "assistant"))
    kind: Mapped[str] = mapped_column(
        Enum("text", "greeting", "generation_error"), default="text", server_default="text",
    )
    content: Mapped[str] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"))
    error_code: Mapped[str | None] = mapped_column(String(3))
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    conversation: Mapped[Conversation] = relationship(lazy="raise")

    @hybrid_property
    def position(self) -> int:
        if self.kind == "generation_error" and self.reply_to_id is not None and self.reply_to_id >= self.id:
            return self.reply_to_id + 1
        return self.variant_group_id if self.variant_group_id is not None else self.id

    @position.inplace.expression
    @classmethod
    def _position_expression(cls):
        return case(
            ((cls.kind == "generation_error") & (cls.reply_to_id >= cls.id), cls.reply_to_id + 1),
            else_=func.coalesce(cls.variant_group_id, cls.id),
        )

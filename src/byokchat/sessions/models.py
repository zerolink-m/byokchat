from sqlalchemy import ForeignKey, Index, LargeBinary, String
from sqlalchemy.dialects.mysql import VARBINARY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from byokchat.db.base import ID, UNIX_TIME, Base, TimestampMixin
from byokchat.users.models import User


class Session(TimestampMixin, Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_user", "user_id", "id"),
        Index("ix_sessions_expiry", "last_login", "id"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ID,
        ForeignKey("users.id", name="fk_sessions_user", ondelete="CASCADE"),
    )
    last_login: Mapped[int] = mapped_column(
        UNIX_TIME,
        comment="Initial login or last successful refresh",
    )
    ip: Mapped[bytes | None] = mapped_column(
        LargeBinary(16).with_variant(VARBINARY(16), "mysql"),
    )
    user_agent: Mapped[str | None] = mapped_column(String(512))
    time_zone: Mapped[str | None] = mapped_column(String(64))
    language: Mapped[str | None] = mapped_column(String(64))
    user: Mapped[User] = relationship(lazy="raise")

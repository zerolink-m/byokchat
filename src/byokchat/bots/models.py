from sqlalchemy import Enum, ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import Base, ID, TimestampMixin


class Bot(TimestampMixin, Base):
    __tablename__ = "bots"
    __table_args__ = (
        Index("ix_bots_user", "user_id", "id"),
        Index("ix_bots_visibility", "visibility", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text)
    system_prompt: Mapped[str | None] = mapped_column(Text)
    greeting: Mapped[str] = mapped_column(Text)
    avatar_url: Mapped[str | None] = mapped_column(String(2048))
    visibility: Mapped[str] = mapped_column(
        Enum("private", "public"), default="private", server_default="private",
    )
    generation_settings: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))

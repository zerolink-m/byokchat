from sqlalchemy import Boolean, Enum, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import ID, Base, TimestampMixin


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    email: Mapped[str] = mapped_column(
        String(254).with_variant(String(254, collation="utf8mb4_0900_as_ci"), "mysql"),
    )
    password: Mapped[str] = mapped_column(String(255), comment="Argon2id hash")
    role: Mapped[str] = mapped_column(
        Enum("admin", "user", name="user_role"), default="user", server_default="user",
    )
    nsfw_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    prompt: Mapped[str | None] = mapped_column(Text)

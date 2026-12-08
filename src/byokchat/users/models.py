from sqlalchemy import JSON, Boolean, Enum, String, Text, UniqueConstraint, false, text, true
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import ID, Base, TimestampMixin
from byokchat.generation.prompt_rules import PROMPT_RULES_VERSION, effective_prompt_rules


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
    prompt_rules_default: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    prompt_rule_overrides: Mapped[dict[str, bool]] = mapped_column(
        JSON, default=dict, server_default=text("('{}')")
    )

    @property
    def prompt_rules(self) -> dict[str, bool]:
        return effective_prompt_rules(self.prompt_rules_default, self.prompt_rule_overrides)

    @property
    def prompt_rules_version(self) -> int:
        return PROMPT_RULES_VERSION

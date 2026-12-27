from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, JSON, SmallInteger, String, false
from sqlalchemy.dialects.mysql import INTEGER, TINYINT, VARCHAR
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import Base, ID, TimestampMixin


U32 = Integer().with_variant(INTEGER(unsigned=True), "mysql")
MODEL_NAME = String(64).with_variant(VARCHAR(64, collation="utf8mb4_0900_bin"), "mysql")


def default_nsfw_rules():
    return {"adult_content": 70, "explicit_sexual_content": 50}


class ServiceSettings(TimestampMixin, Base):
    __tablename__ = "service_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_service_settings_singleton"),)

    id: Mapped[int] = mapped_column(
        SmallInteger().with_variant(TINYINT(unsigned=True), "mysql"), primary_key=True,
        autoincrement=False, default=1, server_default="1",
    )
    generation_defaults: Mapped[dict] = mapped_column(JSON, default=dict)
    fallback_limits: Mapped[dict] = mapped_column(JSON, default=dict)
    analysis_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    analysis_provider_id: Mapped[int | None] = mapped_column(ID, ForeignKey("providers.id", ondelete="SET NULL"))
    analysis_model: Mapped[str | None] = mapped_column(MODEL_NAME)
    analysis_config_version: Mapped[int] = mapped_column(ID, default=1, server_default="1")
    analysis_prompt_version: Mapped[int] = mapped_column(U32, default=1, server_default="1")
    analysis_schema_version: Mapped[int] = mapped_column(U32, default=2, server_default="2")
    analysis_output_tokens: Mapped[int] = mapped_column(U32, default=1024, server_default="1024")
    analysis_interval_seconds: Mapped[int] = mapped_column(U32, default=60, server_default="60")
    analysis_batch_size: Mapped[int] = mapped_column(U32, default=10, server_default="10")
    analysis_max_attempts: Mapped[int] = mapped_column(U32, default=3, server_default="3")
    analysis_lease_seconds: Mapped[int] = mapped_column(U32, default=300, server_default="300")
    real_nsfw_rules: Mapped[dict] = mapped_column(JSON, default=default_nsfw_rules)
    analysis_explanations_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    explanation_config_version: Mapped[int] = mapped_column(ID, default=1, server_default="1")
    analysis_explanation_output_tokens: Mapped[int] = mapped_column(U32, default=4096, server_default="4096")
    analysis_description_max_chars: Mapped[int] = mapped_column(U32, default=350, server_default="350")
    analysis_max_citations: Mapped[int] = mapped_column(U32, default=2, server_default="2")
    analysis_quote_max_chars: Mapped[int] = mapped_column(U32, default=200, server_default="200")
    analysis_explanation_language: Mapped[str] = mapped_column(String(16), default="ru", server_default="ru")

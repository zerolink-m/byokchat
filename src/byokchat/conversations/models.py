from sqlalchemy import Boolean, ForeignKey, Index, JSON, String, Text, case, false, select
from sqlalchemy.dialects.mysql import VARCHAR
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from byokchat.analysis.models import AnalysisExplanation
from byokchat.bots.models import Bot
from byokchat.db.base import Base, ID, TimestampMixin, UNIX_TIME
from byokchat.service_settings import ServiceSettings, U32


class Conversation(TimestampMixin, Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_user", "user_id", "id"),
        Index("ix_conversations_origin_bot", "origin_bot_id", "id"),
        Index("ix_conversations_analysis_queue", "analysis_status", "analysis_next_attempt_at", "id"),
        Index("ix_conversations_analysis_lease", "analysis_status", "analysis_lease_until", "id"),
        Index("ix_conversations_analysis_version", "analysis_config_version", "id"),
        {"sqlite_autoincrement": True},
    )
    _current_config = column_property(
        select(ServiceSettings.analysis_config_version).where(ServiceSettings.id == 1).correlate(None).scalar_subquery(),
        expire_on_flush=False,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    nsfw_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    bot_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("bots.id", ondelete="SET NULL"),
    )
    origin_bot_id: Mapped[int | None] = mapped_column(ID)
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
    analysis_run_id: Mapped[int | None] = mapped_column(ID)
    analysis_source_revision: Mapped[int] = mapped_column(ID, default=1, server_default="1")
    analysis_analyzed_revision: Mapped[int | None] = mapped_column(ID)
    analysis_config_version: Mapped[int | None] = mapped_column(ID)
    analysis_status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    analysis_completed_at: Mapped[int | None] = mapped_column(UNIX_TIME)
    analysis_last_message_id: Mapped[int | None] = mapped_column(ID)
    analysis_result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    real_nsfw: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    analysis_attempts: Mapped[int] = mapped_column(U32, default=0, server_default="0")
    analysis_error: Mapped[str | None] = mapped_column(String(64))
    analysis_next_attempt_at: Mapped[int | None] = mapped_column(UNIX_TIME)
    analysis_lease_until: Mapped[int | None] = mapped_column(UNIX_TIME)
    bot: Mapped[Bot | None] = relationship(lazy="raise")

    # Fetch only status, never the private result/checkpoint in conversation lists.
    _explanation_status = column_property(
        select(case(
            (~(ServiceSettings.analysis_enabled & ServiceSettings.analysis_explanations_enabled), "disabled"),
            (AnalysisExplanation.id.is_(None), "not_requested"),
            ((AnalysisExplanation.source_revision == analysis_source_revision)
             & (AnalysisExplanation.config_version == analysis_config_version)
             & (AnalysisExplanation.explanation_config_version == ServiceSettings.explanation_config_version)
             & (AnalysisExplanation.schema_version == 1), AnalysisExplanation.status),
            else_="stale",
        )).select_from(ServiceSettings).outerjoin(
            AnalysisExplanation, (AnalysisExplanation.conversation_id == id) & (AnalysisExplanation.run_id == analysis_run_id),
        ).where(ServiceSettings.id == 1).correlate_except(ServiceSettings, AnalysisExplanation).scalar_subquery(),
        expire_on_flush=False,
    )

    @property
    def analysis_explanation_status(self) -> str:
        # INSERT does not load the computed status; serialization must not trigger async I/O.
        status = vars(self).get("_explanation_status", "stale") or "disabled"
        if status in ("disabled", "stale"):
            return status
        if not self.analysis_is_current or self.analysis_run_id is None or self.analysis_result is None:
            return "stale"
        return status

    @property
    def analysis_explanations_available(self) -> bool:
        return self.analysis_explanation_status in ("completed", "partial")

    @property
    def analysis_analyzed(self) -> bool:
        return self.analysis_analyzed_revision is not None

    @property
    def analysis_is_current(self) -> bool:
        return bool(
            self.analysis_status == "completed"
            and self.analysis_analyzed_revision is not None
            and self.analysis_analyzed_revision == self.analysis_source_revision
            and self.analysis_config_version is not None
            and self.analysis_config_version == self._current_config
        )

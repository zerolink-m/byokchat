from sqlalchemy import BINARY, JSON, CheckConstraint, Computed, ForeignKey, Index, SmallInteger, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from byokchat.db.base import ID, UNIX_TIME, Base, TimestampMixin
from byokchat.service_settings import MODEL_NAME, U32


class AnalysisRun(TimestampMixin, Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (
        UniqueConstraint("conversation_id", "active_slot", name="uq_analysis_active"),
        Index("ix_analysis_revision", "conversation_id", "source_revision", "config_version"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ID, ForeignKey("conversations.id", ondelete="CASCADE"))
    source_revision: Mapped[int] = mapped_column(ID)
    config_version: Mapped[int] = mapped_column(ID)
    last_message_id: Mapped[int | None] = mapped_column(ID)
    provider_id: Mapped[int] = mapped_column(ID)
    model: Mapped[str] = mapped_column(MODEL_NAME)
    prompt_version: Mapped[int] = mapped_column(U32)
    schema_version: Mapped[int] = mapped_column(U32)
    budget: Mapped[dict] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(16), default="running", server_default="running")
    active_slot: Mapped[int | None] = mapped_column(
        SmallInteger, Computed("CASE WHEN state IN ('running', 'retry_wait') THEN 1 ELSE NULL END", persisted=True),
    )
    lease_token: Mapped[bytes | None] = mapped_column(BINARY(16))
    source_tokens: Mapped[int | None] = mapped_column(ID)
    parts_count: Mapped[int | None] = mapped_column(U32)
    error_code: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[int | None] = mapped_column(UNIX_TIME)


class AnalysisExplanation(TimestampMixin, Base):
    __tablename__ = "analysis_explanations"
    __table_args__ = (
        UniqueConstraint("conversation_id"),
        Index("ix_analysis_explanations_queue", "status", "next_attempt_at", "id"),
        Index("ix_analysis_explanations_lease", "status", "lease_until", "id"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ID, ForeignKey("conversations.id", ondelete="CASCADE"))
    run_id: Mapped[int] = mapped_column(ID, ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    source_revision: Mapped[int] = mapped_column(ID)
    config_version: Mapped[int] = mapped_column(ID)
    explanation_config_version: Mapped[int] = mapped_column(ID, default=1, server_default="1")
    schema_version: Mapped[int] = mapped_column(U32, default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    checkpoint: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    attempts: Mapped[int] = mapped_column(U32, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(64))
    next_attempt_at: Mapped[int | None] = mapped_column(UNIX_TIME)
    lease_until: Mapped[int | None] = mapped_column(UNIX_TIME)
    lease_token: Mapped[bytes | None] = mapped_column(BINARY(16))
    completed_at: Mapped[int | None] = mapped_column(UNIX_TIME)


class AnalysisPart(TimestampMixin, Base):
    __tablename__ = "analysis_parts"
    __table_args__ = (
        UniqueConstraint("run_id", "level", "part_number", name="uq_analysis_part"),
        Index("ix_analysis_parts_state", "run_id", "state", "level", "part_number"),
        CheckConstraint("source_token_end > source_token_start", name="ck_analysis_parts_range"),
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    run_id: Mapped[int] = mapped_column(ID, ForeignKey("analysis_runs.id", ondelete="CASCADE"))
    level: Mapped[int] = mapped_column(U32, default=0, server_default="0")
    part_number: Mapped[int] = mapped_column(U32)
    source_token_start: Mapped[int] = mapped_column(ID)
    source_token_end: Mapped[int] = mapped_column(ID)
    primary_token_count: Mapped[int] = mapped_column(ID, Computed("source_token_end - source_token_start", persisted=True))
    state: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(U32, default=0, server_default="0")
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))

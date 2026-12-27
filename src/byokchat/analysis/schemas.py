from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from byokchat.providers.schemas import ModelID, NonzeroTokens


Positive = Annotated[int, Field(gt=0, le=2**32 - 1)]
Threshold = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    adult_content: Threshold = 70
    explicit_sexual_content: Threshold = 50


class ExplanationSettings(BaseModel):
    analysis_explanations_enabled: bool = False
    analysis_explanation_output_tokens: NonzeroTokens = 4096
    analysis_description_max_chars: Positive = 350
    analysis_max_citations: Positive = 2
    analysis_quote_max_chars: Positive = 200
    analysis_explanation_language: str = Field(default="ru", max_length=16, pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")


class AnalysisSettingsPatch(ExplanationSettings):
    model_config = ConfigDict(extra="forbid", strict=True)

    analysis_enabled: bool = False
    analysis_provider_id: Annotated[int, Field(gt=0, le=2**64 - 1)] | None = None
    analysis_model: ModelID | None = None
    analysis_output_tokens: NonzeroTokens = 1024
    analysis_interval_seconds: Positive = 60
    analysis_batch_size: Positive = 10
    analysis_max_attempts: Positive = 3
    analysis_lease_seconds: Positive = 300
    real_nsfw_rules: Thresholds = Field(default_factory=Thresholds)


class AnalysisSettingsRead(AnalysisSettingsPatch):
    model_config = ConfigDict(from_attributes=True)

    explanation_config_version: int
    analysis_config_version: int
    analysis_prompt_version: int
    analysis_schema_version: int
    configuration_error: str | None = None


class AnalysisTriggerRead(BaseModel):
    conversation_id: int
    status: str
    source_revision: int


class CitationRead(BaseModel):
    message_id: int
    role: Literal["assistant", "user"]
    start_offset: int = Field(description="Inclusive Unicode code point offset.")
    end_offset: int = Field(description="Exclusive Unicode code point offset.")
    quote: str


class ExplanationRead(BaseModel):
    description: str
    citations: list[CitationRead]


class ThresholdDecision(BaseModel):
    score: Threshold
    threshold: Threshold
    triggered: bool


class AnalysisExplanationsRead(BaseModel):
    status: Literal["disabled", "not_requested", "pending", "processing", "completed", "partial", "failed", "stale"]
    is_current: bool = False
    source_revision: int
    schema_version: int = 1
    eligible_count: int = 0
    explained_count: int = 0
    groups: dict[str, ExplanationRead | None] = Field(default_factory=dict)
    subcategories: dict[str, dict[str, ExplanationRead | None]] = Field(default_factory=dict)
    absolute_scores: dict[str, ExplanationRead | None] = Field(default_factory=dict)
    nsfw_decision: dict[str, ThresholdDecision] | None = None

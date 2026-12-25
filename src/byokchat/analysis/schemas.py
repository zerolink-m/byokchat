from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from byokchat.providers.schemas import ModelID, NonzeroTokens


Positive = Annotated[int, Field(gt=0, le=2**32 - 1)]
Threshold = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    adult_content: Threshold = 70
    explicit_sexual_content: Threshold = 50


class AnalysisSettingsPatch(BaseModel):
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

    analysis_config_version: int
    analysis_prompt_version: int
    analysis_schema_version: int
    configuration_error: str | None = None


class AnalysisTriggerRead(BaseModel):
    conversation_id: int
    status: str
    source_revision: int

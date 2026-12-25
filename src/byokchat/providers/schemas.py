from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator
from typing_extensions import NotRequired, TypedDict

from byokchat.outbound.urls import normalize_url
from byokchat.providers.catalog import MAX_TOKEN_LIMIT, effective_catalog

ResponseType = Literal["chat_completions", "responses", "completions"]
ModelID = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\s]+$")]
NonzeroTokens = Annotated[int, Field(strict=True, gt=0, le=MAX_TOKEN_LIMIT)]


class GenerationDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid")
    temperature: float | None = Field(default=None, strict=True, ge=0, le=2)
    top_p: float | None = Field(default=None, strict=True, gt=0, le=1)
    max_output_tokens: NonzeroTokens | None = None


class SamplingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    temperature: float | None = Field(default=None, strict=True, ge=0, le=2)
    top_p: float | None = Field(default=None, strict=True, gt=0, le=1)
    default_output_tokens: NonzeroTokens | None = None


class LimitsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context_window: NonzeroTokens | None = None
    max_input_tokens: NonzeroTokens | None = None
    max_output_tokens: NonzeroTokens | None = None

    @model_validator(mode="after")
    def validate_token_limits(self) -> Self:
        if self.context_window == 1:
            raise ValueError("The context window must allow input and output.")
        if self.context_window is not None:
            if self.max_output_tokens is not None and self.max_output_tokens >= self.context_window:
                raise ValueError("The output limit must be smaller than the context window.")
            if self.max_input_tokens is not None and self.max_input_tokens > self.context_window:
                raise ValueError("The input limit must fit the context window.")
        return self


class CatalogMetadata(TypedDict, total=False):
    name: str
    description: str
    context_window: NonzeroTokens
    max_input_tokens: NonzeroTokens
    max_output_tokens: NonzeroTokens
    supported_parameters: list[str]
    endpoints: list[str]
    input_modalities: list[str]
    output_modalities: list[str]
    tokenizer_label: str
    pricing: dict[str, str]
    default_parameters: dict[str, int | float]


class CatalogModelData(TypedDict):
    type: Literal["manual", "discovered"]
    available: bool
    context_window: NotRequired[NonzeroTokens | None]
    max_input_tokens: NotRequired[NonzeroTokens | None]
    max_output_tokens: NotRequired[NonzeroTokens | None]
    tokenizer: NotRequired[str | None]
    output_limit_parameter: NotRequired[Literal[
        "max_completion_tokens", "max_tokens", "max_output_tokens", "none",
    ] | None]
    generation_defaults: NotRequired[dict[str, int | float | None] | None]
    catalog: NotRequired[CatalogMetadata]


class CatalogData(BaseModel):
    models: dict[str, CatalogModelData]
    models_synced_at: int | None


class ModelOverrides(LimitsPatch):
    tokenizer: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    output_limit_parameter: Literal[
        "max_completion_tokens", "max_tokens", "max_output_tokens", "none",
    ] | None = None


class ModelSettings(ModelOverrides):
    type: Literal["manual", "discovered"] = "manual"
    available: bool = True
    generation_defaults: GenerationDefaults | None = None


class ModelSettingsPatch(ModelOverrides, SamplingPatch):
    pass


class ModelSettingsPatchBody(BaseModel):
    model_id: ModelID
    settings: ModelSettingsPatch


class ModelSettingsData(BaseModel):
    id: str
    settings: ModelSettingsPatch


ModelCatalog = Annotated[dict[ModelID, ModelSettings], Field(max_length=5000)]


class ProviderCreate(BaseModel):
    base_url: Annotated[str, Field(min_length=1, max_length=255)]
    api_type: Literal["openai_compatible_api"] = "openai_compatible_api"
    auth_key: Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[!-~]+$")] | None = None
    response_type: ResponseType = "chat_completions"
    models: ModelCatalog = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        normalized = normalize_url(value, provider=True)
        if len(normalized) > 255:
            raise ValueError("The normalized URL cannot be longer than 255 characters.")
        return normalized


class ProviderPatch(ProviderCreate):
    base_url: Annotated[str, Field(min_length=1, max_length=255)] = ""


class ProviderRead(ProviderCreate):
    id: int
    user_id: int
    models: dict[str, CatalogModelData]
    models_synced_at: int | None
    added_at: int
    updated_at: int

    @field_validator("models", mode="before")
    @classmethod
    def resolve_models(cls, models: dict, info: ValidationInfo) -> dict:
        return effective_catalog(models, info.data.get("response_type"))

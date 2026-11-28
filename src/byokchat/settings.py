from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

from pydantic import Field, HttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(repr=False)
    jwt_secret: str = Field(min_length=32, repr=False)
    access_ttl: ClassVar[int] = 3600
    session_idle_days: ClassVar[int] = 60
    session_cleanup_interval_seconds: int = Field(default=3600, ge=1)
    providers_catalog_interval_seconds: int = Field(default=3600, ge=1)
    provider_timeout_seconds: float = Field(default=60, gt=0, le=300)
    generation_lease_seconds: int = Field(default=900, ge=30)
    generation_cleanup_interval_seconds: int = Field(default=60, ge=1)
    memory_max_tokens: int = Field(default=512, ge=32, le=4096)
    background_jobs: bool = True
    public_static_content_address: HttpUrl = HttpUrl("https://byok.9x9.fun/static/user/")
    static_content_storage: Path = Path("/var/www/byokchat/static/user/")

    @field_validator("database_url")
    @classmethod
    def require_async_mysql(cls, value: str) -> str:
        if make_url(value).drivername != "mysql+asyncmy":
            raise ValueError("DATABASE_URL must use mysql+asyncmy")
        return value

    @field_validator("public_static_content_address")
    @classmethod
    def require_public_directory_url(cls, value: HttpUrl) -> HttpUrl:
        url = urlsplit(str(value))
        if not url.path.endswith("/") or url.query or url.fragment or url.username or url.password:
            raise ValueError("PUBLIC_STATIC_CONTENT_ADDRESS must be a directory URL without credentials or parameters")
        return value

    @field_validator("static_content_storage")
    @classmethod
    def require_absolute_storage_path(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("STATIC_CONTENT_STORAGE must be an absolute path")
        return value

"""Fail-fast startup environment validation powered by ``pydantic-settings``."""

from __future__ import annotations

import os

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _has_versioned_kek() -> bool:
    return any(
        k.startswith("BYOK_MASTER_KEY_V") and v.strip() for k, v in os.environ.items()
    )


class EchoGateEnvSettings(BaseSettings):
    """Validates critical cross-field invariants on startup."""

    model_config = SettingsConfigDict(extra="ignore")

    PYTHON_ENV: str = "development"
    DATABASE_URL: str = ""
    REDIS_URL: str = "redis://localhost:6379/0"
    CORS_ORIGINS: str = ""
    CORS_ALLOW_CREDENTIALS: bool = True
    BYOK_ENABLED: bool = False
    BYOK_MASTER_KEY: str = ""
    MAX_REQUEST_BODY_BYTES: int = Field(default=4 * 1024 * 1024, ge=0)
    REQUEST_RATE_LIMIT_MAX_REQUESTS: int = Field(default=600, ge=0)
    REQUEST_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, ge=1)

    @model_validator(mode="after")
    def validate_production_invariants(self) -> EchoGateEnvSettings:
        env = self.PYTHON_ENV.strip().lower()
        if env == "production":
            if not self.DATABASE_URL.strip():
                raise ValueError("DATABASE_URL must be set in production.")
        if self.BYOK_ENABLED and not (
            self.BYOK_MASTER_KEY.strip() or _has_versioned_kek()
        ):
            raise ValueError(
                "BYOK_MASTER_KEY (or BYOK_MASTER_KEY_V*) must be set when BYOK_ENABLED=true."
            )
        return self


def validate_startup_env() -> EchoGateEnvSettings:
    """Validate process environment variables and raise ValidationError on failure."""
    return EchoGateEnvSettings()

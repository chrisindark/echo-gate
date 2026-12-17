from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ProviderCredentialCreate(BaseModel):
    provider: str = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Upstream provider, e.g. openai, gemini, claude, groq",
    )
    label: str = Field(
        ..., min_length=1, max_length=100, description="A recognizable label"
    )
    api_key: str = Field(
        ..., min_length=1, max_length=4096, description="The upstream provider key"
    )


class ProviderCredentialResponse(BaseModel):
    """Metadata only — ciphertext and plaintext never appear on the wire."""

    id: int
    tenant_id: str
    provider: str
    label: str
    key_suffix: str
    fingerprint: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class KEKRewrapRequest(BaseModel):
    to_version: int | None = Field(
        default=None, ge=1, description="KEK version to rewrap to (defaults to active)"
    )


class KEKRewrapResponse(BaseModel):
    rewrapped: int
    skipped: int
    to_version: int

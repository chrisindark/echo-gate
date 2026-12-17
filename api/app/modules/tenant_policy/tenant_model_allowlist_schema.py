"""Request/response schemas for per-tenant model allowlist administration."""

from __future__ import annotations

from pydantic import BaseModel, Field


class TenantModelAllowlistCreate(BaseModel):
    """Create or enable one allowed (service, model) row for a tenant."""

    tenant_id: str = Field(
        description="Tenant the row applies to.",
        min_length=1,
        max_length=100,
    )
    service: str = Field(
        description="Provider service name (e.g. 'openai', 'claude').",
        min_length=1,
        max_length=50,
    )
    model: str = Field(
        description="Model id allowed for the tenant/provider.",
        min_length=1,
        max_length=200,
    )


class TenantModelAllowlistResponse(BaseModel):
    """Metadata for one allowlist row; no secrets are stored here."""

    id: int
    tenant_id: str
    service: str
    model: str
    is_active: bool
    created_at: str

    model_config = {"from_attributes": True}


class TenantModelAllowlistUpdate(BaseModel):
    """Partial update; only ``is_active`` is mutable."""

    is_active: bool


class EffectiveModelSet(BaseModel):
    """Resolved effective model set for a tenant/key."""

    tenant_id: str
    allowed_models: dict[str, list[str]] = Field(
        description="Provider service -> sorted list of allowed model ids."
    )
    source: str = Field(
        description="'global' when no tenant rows exist, 'tenant' when the "
        "tenant's allowlist restricts the global set."
    )

"""Schemas for the admin per-tenant usage summary (Phase 8.5)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class TenantUsageSummaryItem(BaseModel):
    tenant_id: str
    requests: int = 0
    total_cost: float = 0.0
    total_tokens: int = 0
    avg_latency_ms: float = 0.0
    cache_hits: int = 0
    cache_hit_rate: float = 0.0
    active_keys: int = 0
    total_keys: int = 0
    last_request_at: datetime | None = None


class TenantUsageSummaryResponse(BaseModel):
    time_range: str | None = None
    tenants: list[TenantUsageSummaryItem]

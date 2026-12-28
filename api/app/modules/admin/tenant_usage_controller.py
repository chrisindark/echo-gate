"""Admin per-tenant usage summary endpoint (Phase 8.5).

Shares the ``keys:read`` scope with the key console so an operator key scoped
for key management can inspect the usage of the tenants it manages.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from app.core.guards import require_admin_scope
from app.core.responses import BaseAPIResponse
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.admin.tenant_usage_schema import TenantUsageSummaryResponse
from app.modules.admin.tenant_usage_service import (
    TenantUsageSummaryService,
    get_tenant_usage_summary_service,
)

RequireTenantUsageRead = require_admin_scope("keys:read")

api_v1_router = APIRouter(
    prefix="/api/v1/admin/tenants",
    tags=["Tenant Usage (Admin)"],
)


@api_v1_router.get(
    "/usage",
    response_model=BaseAPIResponse[TenantUsageSummaryResponse],
)
def get_tenant_usage_summary(
    admin: AdminKeyIdentity = Depends(RequireTenantUsageRead),
    time_range: str | None = Query(
        None,
        description="Time range shortcut: 1h, 3h, 6h, 12h, 1d, 3d, 7d, 14d, 30d",
    ),
    start_time: datetime | None = Query(
        None, description="Start time for the usage window"
    ),
    end_time: datetime | None = Query(
        None, description="End time for the usage window"
    ),
    tenant_id: str | None = Query(None, description="Optional tenant ID filter"),
    service: TenantUsageSummaryService = Depends(get_tenant_usage_summary_service),
):
    """Per-tenant requests, spend, tokens, latency, cache hits, and key counts."""
    data = service.get_tenant_usage_summary(
        time_range=time_range,
        start_time=start_time,
        end_time=end_time,
        tenant_id=tenant_id,
        admin=admin,
    )
    return BaseAPIResponse.success_response(data)

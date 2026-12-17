"""Admin retention sweep and tenant data export/erasure endpoints (Phase 7.2)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.dependencies import get_llm_router_service, get_redis_service
from app.core.guards import require_admin_scope
from app.core.responses import BaseAPIResponse
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.retention.retention_schema import (
    RetentionSweepResponse,
    TenantDataExportResponse,
    TenantEraseRequest,
    TenantEraseResponse,
)
from app.modules.retention.retention_service import RetentionService

logger = logging.getLogger(__name__)

api_v1_router = APIRouter(prefix="/api/v1/admin", tags=["Retention (Admin)"])

RequireRetentionRead = require_admin_scope("retention:read")
RequireRetentionWrite = require_admin_scope("retention:write")


@api_v1_router.post(
    "/retention/sweep",
    response_model=BaseAPIResponse[RetentionSweepResponse],
)
async def run_retention_sweep(
    dry_run: bool = Query(True, description="Count matching rows without deleting."),
    _identity: AdminKeyIdentity = Depends(RequireRetentionWrite),
):
    """Run the retention sweep now (also runs on Celery beat schedule)."""
    try:
        result = RetentionService().run_retention_sweep(dry_run=dry_run)
        return BaseAPIResponse.success_response(result)
    except Exception:
        logger.exception("Retention sweep failed")
        raise HTTPException(status_code=500, detail="Retention sweep failed")


class TenantExportRequest(BaseModel):
    limit_per_table: int = Field(default=10000, ge=1, le=50000)


@api_v1_router.post(
    "/tenants/{tenant_id}/export",
    response_model=BaseAPIResponse[TenantDataExportResponse],
)
async def export_tenant_data(
    tenant_id: str,
    body: TenantExportRequest | None = None,
    _identity: AdminKeyIdentity = Depends(RequireRetentionRead),
):
    """Export tenant-scoped DB rows for the given tenant (no cross-tenant access)."""
    limit_per_table = body.limit_per_table if body else 10000
    try:
        result = RetentionService().export_tenant_data(
            tenant_id=tenant_id, limit_per_table=limit_per_table
        )
        return BaseAPIResponse.success_response(result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception:
        logger.exception("Tenant export failed")
        raise HTTPException(status_code=500, detail="Tenant export failed")


@api_v1_router.post(
    "/tenants/{tenant_id}/erase",
    response_model=BaseAPIResponse[TenantEraseResponse],
)
async def erase_tenant_data(
    tenant_id: str,
    body: TenantEraseRequest,
    _identity: AdminKeyIdentity = Depends(RequireRetentionWrite),
    router=Depends(get_llm_router_service),
    redis_service=Depends(get_redis_service),
):
    """Erase tenant DB rows and tenant-scoped cache entries.

    Dry-run by default. Real erasure requires confirm=true.
    """
    clean = (tenant_id or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="tenant_id is required")
    if not body.dry_run and not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="confirm=true is required when dry_run is false",
        )

    service = RetentionService()
    try:
        db_results = service.erase_tenant_db(tenant_id=clean, dry_run=body.dry_run)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception:
        logger.exception("Tenant DB erasure failed")
        raise HTTPException(status_code=500, detail="Tenant DB erasure failed")

    qdrant_matched = 0
    qdrant_deleted = 0
    redis_deleted = 0
    redis_errors = 0
    qdrant_error = None
    cache_service = getattr(router, "llm_cache_service", None)
    try:
        (
            redis_deleted,
            redis_errors,
            qdrant_matched,
            qdrant_deleted,
            qdrant_error,
        ) = await service.erase_tenant_cache(
            tenant_id=clean,
            dry_run=body.dry_run,
            llm_cache_service=cache_service,
            redis_service=redis_service,
        )
    except Exception:
        logger.exception("Tenant cache erasure failed")
        qdrant_error = "cache_erasure_failed"

    return BaseAPIResponse.success_response(
        TenantEraseResponse(
            tenant_id=clean,
            dry_run=body.dry_run,
            db=db_results,
            redis_deleted=redis_deleted,
            redis_errors=redis_errors,
            qdrant_matched=qdrant_matched,
            qdrant_deleted=qdrant_deleted,
            qdrant_error=qdrant_error,
        )
    )

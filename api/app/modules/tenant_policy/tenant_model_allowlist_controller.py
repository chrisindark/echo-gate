"""Admin CRUD endpoints for per-tenant model allowlists (Phase 8.3).

Every route is gated by :class:`~app.core.guards.AdminApiKeyGuard` with a
``keys:write`` or ``keys:read`` scope. Admin mutations run inside
``system_rls_context()`` and require an authenticated
:class:`~app.modules.admin.admin_api_keys_service.AdminKeyIdentity`.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.guards import require_admin_scope
from app.core.responses import BaseAPIResponse
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.tenant_policy.tenant_model_allowlist_schema import (
    EffectiveModelSet,
    TenantModelAllowlistCreate,
    TenantModelAllowlistResponse,
    TenantModelAllowlistUpdate,
)
from app.modules.tenant_policy.tenant_model_allowlist_service import (
    tenant_model_allowlist_service,
)

logger = logging.getLogger(__name__)

api_v1_router = APIRouter(
    prefix="/api/v1/admin/tenant-models", tags=["Tenant Models (Admin)"]
)

RequireModelsRead = require_admin_scope("keys:read")
RequireModelsWrite = require_admin_scope("keys:write")


@api_v1_router.post(
    "/",
    response_model=BaseAPIResponse[TenantModelAllowlistResponse],
    status_code=status.HTTP_201_CREATED,
)
def create_allowlist_entry(
    data: TenantModelAllowlistCreate,
    admin: AdminKeyIdentity = Depends(RequireModelsWrite),
):
    """Allow a model for a tenant (create or reactivate)."""
    try:
        record = tenant_model_allowlist_service.create_allowlist_entry(data, admin)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return BaseAPIResponse.success_response(
        TenantModelAllowlistResponse.model_validate(record),
        status_code=status.HTTP_201_CREATED,
    )


@api_v1_router.get(
    "/",
    response_model=BaseAPIResponse[list[TenantModelAllowlistResponse]],
)
def list_allowlist_entries(
    admin: AdminKeyIdentity = Depends(RequireModelsRead),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    tenant_id: str | None = Query(None, description="Filter by tenant"),
    service: str | None = Query(None, description="Filter by provider"),
    is_active: bool | None = Query(None, description="Filter by active flag"),
):
    """List allowlist rows across every tenant, with optional filters."""
    rows, total = tenant_model_allowlist_service.list_allowlist(
        admin,
        skip=skip,
        limit=limit,
        tenant_id=tenant_id,
        service=service,
        is_active=is_active,
    )
    return BaseAPIResponse.success_response(
        [TenantModelAllowlistResponse.model_validate(r) for r in rows]
    )


@api_v1_router.get(
    "/effective",
    response_model=BaseAPIResponse[EffectiveModelSet],
)
def get_effective_model_set(
    admin: AdminKeyIdentity = Depends(RequireModelsRead),
    tenant_id: str = Query(..., description="Tenant to resolve the model set for"),
):
    """Resolve the effective model set for a tenant (global or allowlist-restricted)."""
    effective = tenant_model_allowlist_service.get_effective_model_set(tenant_id)
    return BaseAPIResponse.success_response(effective)


@api_v1_router.patch(
    "/{tenant_id}/{service}/{model}",
    response_model=BaseAPIResponse[TenantModelAllowlistResponse],
)
def update_allowlist_entry(
    tenant_id: str,
    service: str,
    model: str,
    data: TenantModelAllowlistUpdate,
    admin: AdminKeyIdentity = Depends(RequireModelsWrite),
):
    """Activate or deactivate one allowlist row."""
    record = tenant_model_allowlist_service.update_allowlist_entry(
        tenant_id, service, model, data, admin
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No allowlist row for tenant={tenant_id}, "
                f"service={service}, model={model}"
            ),
        )
    return BaseAPIResponse.success_response(
        TenantModelAllowlistResponse.model_validate(record)
    )


@api_v1_router.delete(
    "/{tenant_id}/{service}/{model}",
    response_model=BaseAPIResponse[None],
)
def delete_allowlist_entry(
    tenant_id: str,
    service: str,
    model: str,
    admin: AdminKeyIdentity = Depends(RequireModelsWrite),
):
    """Delete one allowlist row permanently."""
    if not tenant_model_allowlist_service.delete_allowlist_entry(
        tenant_id, service, model, admin
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No allowlist row for tenant={tenant_id}, "
                f"service={service}, model={model}"
            ),
        )
    return BaseAPIResponse.success_response(None)

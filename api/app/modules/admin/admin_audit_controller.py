"""Read surface for the admin audit trail (``audit:read`` scope)."""

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from app.core.guards import require_admin_scope
from app.core.responses import BaseAPIResponse
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.admin.admin_audit_log_service import (
    AdminAuditLogService,
    get_admin_audit_log_service,
)
from app.modules.admin.admin_audit_schema import (
    AdminAuditLogListResponse,
    AdminAuditLogResponse,
)

RequireAuditRead = require_admin_scope("audit:read")

api_v1_router = APIRouter(
    prefix="/api/v1/admin/audit-log", tags=["Admin Audit Log (Admin)"]
)


@api_v1_router.get(
    "/",
    response_model=BaseAPIResponse[AdminAuditLogListResponse],
)
def list_audit_logs(
    admin: AdminKeyIdentity = Depends(RequireAuditRead),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    actor_admin_key_id: int | None = Query(None),
    action: str | None = Query(None, description="Exact action filter"),
    target_contains: str | None = Query(None),
    request_id: str | None = Query(None),
    created_from: datetime | None = Query(None),
    created_to: datetime | None = Query(None),
    audit_service: AdminAuditLogService = Depends(get_admin_audit_log_service),
):
    """List privileged admin actions, newest first."""
    logs, total = audit_service.list_logs(
        admin,
        skip=skip,
        limit=limit,
        actor_admin_key_id=actor_admin_key_id,
        action=action,
        target_contains=target_contains,
        request_id=request_id,
        created_from=created_from,
        created_to=created_to,
    )
    return BaseAPIResponse.success_response(
        AdminAuditLogListResponse(
            logs=[AdminAuditLogResponse.model_validate(row) for row in logs],
            total=total,
            skip=skip,
            limit=limit,
        )
    )

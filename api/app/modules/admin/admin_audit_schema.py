"""Schemas for the admin audit-log read surface."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AdminAuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_admin_key_id: int | None
    action: str
    target: str
    request_id: str | None
    created_at: datetime | None


class AdminAuditLogListResponse(BaseModel):
    logs: list[AdminAuditLogResponse]
    total: int
    skip: int
    limit: int

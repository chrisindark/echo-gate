from __future__ import annotations

from pydantic import BaseModel


class RetentionSweepRequest(BaseModel):
    dry_run: bool = True


class RetentionTableResult(BaseModel):
    table: str
    retention_days: int | None = None
    cutoff: str | None = None
    matched: int = 0
    deleted: int = 0
    skipped: bool = False
    reason: str | None = None


class RetentionSweepResponse(BaseModel):
    dry_run: bool
    enabled: bool
    results: list[RetentionTableResult]


class TenantDataExportResponse(BaseModel):
    tenant_id: str
    tables: dict[str, list[dict]]
    counts: dict[str, int]
    truncated: dict[str, bool]


class TenantEraseRequest(BaseModel):
    dry_run: bool = True
    # Safety latch: real erasure requires explicit confirmation.
    confirm: bool = False


class TenantEraseTableResult(BaseModel):
    name: str
    matched: int = 0
    deleted: int = 0


class TenantEraseResponse(BaseModel):
    tenant_id: str
    dry_run: bool
    db: list[TenantEraseTableResult]
    redis_deleted: int = 0
    redis_errors: int = 0
    qdrant_matched: int = 0
    qdrant_deleted: int = 0
    qdrant_error: str | None = None

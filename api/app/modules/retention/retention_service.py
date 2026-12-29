"""Retention sweep and tenant data export/erasure (Phase 7.2).

Design constraints:
- Retention/erasure are privileged admin actions (routes guarded by admin scope;
  audit row written by AdminAuditMiddleware on success).
- DB sweeps run under system RLS context so they can see all tenants.
- Tenant export/erasure are tenant-scoped: queries filter by tenant_id.
- Cache erasure uses the same Qdrant bulk-evict + Redis exact-hash purge path as
  admin cache eviction; failures are surfaced in the result but do not crash.
- No prompt/response content is written to logs by this module.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import config
from app.core.database import SessionFactory, SessionLocal
from app.core.rls import rls_context, system_rls_context
from app.modules.api_keys.api_keys_model import ApiKey
from app.modules.cache_audit.cache_audit_model import CacheEvaluation
from app.modules.conversation.conversation_model import Conversation, Message
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.llm_quota.llm_quota_model import LlmQuotaRule
from app.modules.llm_usage.llm_usage_model import LlmUsageLog
from app.modules.provider_credentials.provider_credentials_model import (
    ProviderCredential,
)
from app.modules.retention.retention_schema import (
    RetentionSweepResponse,
    RetentionTableResult,
    TenantDataExportResponse,
    TenantEraseTableResult,
)
from app.modules.shadow_cache.shadow_cache_model import ShadowCacheEvaluation
from app.modules.tenant_policy.tenant_policy_model import TenantPrivacyPolicy

logger = logging.getLogger(__name__)

# Per-table retention config: (table name, model, created_at column, config attr)
_RETENTION_TABLES: tuple[tuple[str, type, Any, str], ...] = (
    (
        "gateway_requests",
        GatewayRequestLog,
        GatewayRequestLog.created_at,
        "RETENTION_GATEWAY_REQUESTS_DAYS",
    ),
    ("llm_usage_logs", LlmUsageLog, LlmUsageLog.created_at, "RETENTION_LLM_USAGE_DAYS"),
    (
        "shadow_cache_evaluations",
        ShadowCacheEvaluation,
        ShadowCacheEvaluation.created_at,
        "RETENTION_SHADOW_CACHE_EVALUATIONS_DAYS",
    ),
    (
        "cache_evaluations",
        CacheEvaluation,
        CacheEvaluation.created_at,
        "RETENTION_CACHE_EVALUATIONS_DAYS",
    ),
)

# Tenant-scoped tables for export/erasure. Order matters for erasure:
# children before parents where FKs exist.
# - cache_evaluations/shadow_cache_evaluations reference gateway_requests.id (SET NULL)
# - messages reference conversations.id
_TENANT_TABLES: tuple[tuple[str, type, Any], ...] = (
    ("cache_evaluations", CacheEvaluation, CacheEvaluation.tenant_id),
    (
        "shadow_cache_evaluations",
        ShadowCacheEvaluation,
        ShadowCacheEvaluation.tenant_id,
    ),
    ("messages", Message, Message.tenant_id),
    ("conversations", Conversation, Conversation.tenant_id),
    ("gateway_requests", GatewayRequestLog, GatewayRequestLog.tenant_id),
    ("llm_usage_logs", LlmUsageLog, LlmUsageLog.tenant_id),
    ("provider_credentials", ProviderCredential, ProviderCredential.tenant_id),
    ("api_keys", ApiKey, ApiKey.tenant_id),
    ("llm_quota_rules", LlmQuotaRule, LlmQuotaRule.tenant_id),
    ("tenant_privacy_policies", TenantPrivacyPolicy, TenantPrivacyPolicy.tenant_id),
)

# Public alias for callers (e.g. organization deletion) that must purge every
# tenant-scoped existing table without duplicating the model list.
TENANT_SCOPED_TABLES = _TENANT_TABLES


def _cutoff(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


class RetentionService:
    def __init__(self, session_factory: SessionFactory | None = None):
        self._session_factory = session_factory or SessionLocal

    def _session(self) -> Session:
        return self._session_factory()

    def run_retention_sweep(self, *, dry_run: bool = False) -> RetentionSweepResponse:
        """Delete rows older than per-table retention windows.

        Runs under system RLS context. Tables with retention days <= 0 are
        skipped. Dry-run counts matching rows without deleting.
        """
        results: list[RetentionTableResult] = []
        enabled = bool(getattr(config, "RETENTION_ENABLED", False))
        batch_size = int(getattr(config, "RETENTION_SWEEP_BATCH_SIZE", 1000) or 1000)

        with system_rls_context():
            with self._session() as session:
                for table_name, model, created_at_col, cfg_attr in _RETENTION_TABLES:
                    days = int(getattr(config, cfg_attr, 0) or 0)
                    if days <= 0:
                        results.append(
                            RetentionTableResult(
                                table=table_name,
                                retention_days=days,
                                skipped=True,
                                reason="retention_disabled_for_table",
                            )
                        )
                        continue

                    cutoff = _cutoff(days)
                    matched = int(
                        session.execute(
                            select(func.count())
                            .select_from(model)
                            .where(created_at_col < cutoff)
                        ).scalar_one()
                        or 0
                    )
                    deleted = 0
                    if not dry_run and matched > 0:
                        # Batched deletes avoid long locks on large tables.
                        while True:
                            ids = [
                                row[0]
                                for row in session.execute(
                                    select(model.id)
                                    .where(created_at_col < cutoff)
                                    .limit(batch_size)
                                ).all()
                            ]
                            if not ids:
                                break
                            result = session.execute(
                                delete(model).where(model.id.in_(ids))
                            )
                            session.commit()
                            deleted += int(result.rowcount or 0)
                            if len(ids) < batch_size:
                                break
                    results.append(
                        RetentionTableResult(
                            table=table_name,
                            retention_days=days,
                            cutoff=cutoff.isoformat(),
                            matched=matched,
                            deleted=0 if dry_run else deleted,
                        )
                    )

        logger.info(
            "Retention sweep complete (dry_run=%s, enabled=%s): %s",
            dry_run,
            enabled,
            [(r.table, r.matched, r.deleted, r.skipped) for r in results],
        )
        return RetentionSweepResponse(dry_run=dry_run, enabled=enabled, results=results)

    def export_tenant_data(
        self, *, tenant_id: str, limit_per_table: int = 10000
    ) -> TenantDataExportResponse:
        """Export tenant-scoped rows. Never crosses tenant boundaries."""
        clean = (tenant_id or "").strip()
        if not clean:
            raise ValueError("tenant_id is required")
        limit_per_table = max(1, min(int(limit_per_table), 50000))

        tables: dict[str, list[dict]] = {}
        counts: dict[str, int] = {}
        truncated: dict[str, bool] = {}

        with rls_context(clean):
            with self._session() as session:
                for table_name, model, tenant_col in _TENANT_TABLES:
                    base = (
                        select(model)
                        .where(tenant_col == clean)
                        .order_by(model.id.asc())
                    )
                    total = int(
                        session.execute(
                            select(func.count())
                            .select_from(model)
                            .where(tenant_col == clean)
                        ).scalar_one()
                        or 0
                    )
                    rows = session.execute(base.limit(limit_per_table)).scalars().all()
                    tables[table_name] = [self._row_to_dict(row) for row in rows]
                    counts[table_name] = total
                    truncated[table_name] = total > len(rows)

        return TenantDataExportResponse(
            tenant_id=clean,
            tables=tables,
            counts=counts,
            truncated=truncated,
        )

    def erase_tenant_db(
        self, *, tenant_id: str, dry_run: bool
    ) -> list[TenantEraseTableResult]:
        """Delete tenant rows from log tables.

        Runs under the tenant's RLS context so Postgres policies bind the delete
        to that tenant even if a query is malformed.
        """
        clean = (tenant_id or "").strip()
        if not clean:
            raise ValueError("tenant_id is required")

        results: list[TenantEraseTableResult] = []
        with rls_context(clean):
            with self._session() as session:
                for table_name, model, tenant_col in _TENANT_TABLES:
                    matched = int(
                        session.execute(
                            select(func.count())
                            .select_from(model)
                            .where(tenant_col == clean)
                        ).scalar_one()
                        or 0
                    )
                    deleted = 0
                    if not dry_run and matched > 0:
                        res = session.execute(delete(model).where(tenant_col == clean))
                        session.commit()
                        deleted = int(res.rowcount or 0)
                    results.append(
                        TenantEraseTableResult(
                            name=table_name, matched=matched, deleted=deleted
                        )
                    )
        return results

    async def erase_tenant_cache(
        self,
        *,
        tenant_id: str,
        dry_run: bool,
        llm_cache_service: Any = None,
        redis_service: Any = None,
        extra_redis_keys: list[str] | None = None,
    ) -> tuple[int, int, int, int, str | None]:
        """Evict tenant vector-cache entries and matching Redis exact-hash keys.

        ``extra_redis_keys`` lets callers (e.g. orphaned-org cleanup) supply
        Redis exact keys discovered independently of the vector cache, so they
        are still removed when the vector backend is unavailable.

        Returns (redis_deleted, redis_errors, qdrant_matched, qdrant_deleted, qdrant_error).
        """
        clean = (tenant_id or "").strip()
        if not clean:
            raise ValueError("tenant_id is required")

        redis_deleted = 0
        redis_errors = 0
        qdrant_matched = 0
        qdrant_deleted = 0
        qdrant_error: str | None = None
        exact_hashes: list[str] = []

        if llm_cache_service is None:
            qdrant_error = "qdrant_cache_service_unavailable"
        else:
            try:
                purge = getattr(llm_cache_service, "purge_tenant", None)
                if purge is None:
                    purge = llm_cache_service.bulk_evict
                    plan = await asyncio.to_thread(
                        purge,
                        tenant_id=clean,
                        limit=int(
                            getattr(config, "BULK_EVICT_MAX_POINTS", 1000) or 1000
                        ),
                        dry_run=dry_run,
                    )
                else:
                    plan = await asyncio.to_thread(
                        purge,
                        tenant_id=clean,
                        dry_run=dry_run,
                        batch_size=int(
                            getattr(config, "BULK_EVICT_MAX_POINTS", 1000) or 1000
                        ),
                    )
                qdrant_matched = int(plan.get("matched") or 0)
                qdrant_deleted = int(plan.get("deleted") or 0)
                exact_hashes = list(plan.get("exact_hashes") or [])
            except Exception as e:
                qdrant_error = str(e)
                logger.exception("Tenant erasure Qdrant eviction failed")

        redis_keys = list(dict.fromkeys([*exact_hashes, *(extra_redis_keys or [])]))
        if not dry_run and redis_service is not None and redis_keys:
            for exact_hash in redis_keys:
                try:
                    await redis_service.delete(exact_hash)
                    redis_deleted += 1
                except Exception:
                    redis_errors += 1
                    logger.warning(
                        "Tenant erasure Redis delete failed (tenant redacted)"
                    )

        return redis_deleted, redis_errors, qdrant_matched, qdrant_deleted, qdrant_error

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        sensitive = {
            "key_hash",
            "ciphertext",
            "nonce",
            "fingerprint",
        }
        data: dict[str, Any] = {}
        for column in row.__table__.columns:
            if column.name in sensitive:
                continue
            value = getattr(row, column.name)
            if isinstance(value, datetime):
                data[column.name] = value.isoformat()
            else:
                data[column.name] = value
        return data

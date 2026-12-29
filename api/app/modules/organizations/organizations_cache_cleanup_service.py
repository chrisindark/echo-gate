"""Cleanup of cache entries left behind by deleted organisations.

Organisation deletion removes DB rows and attempts an immediate cache purge,
but a cache outage can leave Qdrant/pgvector vectors and Redis exact-cache
keys behind. Because there is no FK between the cache and ``organizations``,
the sweep discovers ``org_*`` tenant ids from cache metadata, compares them to
live organisations, and purges only those that are no longer live. Active
organisations are never touched.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy import select

from app.core.database import SessionFactory, SessionLocal
from app.core.rls import system_rls_context
from app.modules.organizations.organizations_model import Organization
from app.modules.organizations.organizations_schema import (
    OrphanedOrgCacheCleanupResponse,
    OrphanedOrgCacheTenantResult,
)
from app.modules.organizations.organizations_service import ORG_TENANT_PREFIX
from app.modules.retention.retention_service import RetentionService

logger = logging.getLogger(__name__)

_SHA256_HEX_CHARS = frozenset("0123456789abcdef")


class OrganizationCacheCleanupService:
    def __init__(
        self,
        session_factory: SessionFactory | None = None,
        retention_service: RetentionService | None = None,
    ) -> None:
        self._session_factory = session_factory or SessionLocal
        self._retention = retention_service or RetentionService(
            session_factory=self._session_factory
        )

    def _live_org_tenant_ids(self) -> set[str]:
        with system_rls_context():
            with self._session_factory() as session:
                return {
                    str(tenant_id)
                    for tenant_id in session.scalars(
                        select(Organization.tenant_id)
                    ).all()
                    if tenant_id
                }

    async def _discover_redis_cache_keys(
        self, redis_service: Any
    ) -> tuple[dict[str, list[str]], str | None]:
        if redis_service is None:
            return {}, None
        scan = getattr(redis_service, "scan_keys", None)
        if scan is None:
            return {}, "redis_scan_unsupported"
        try:
            keys = await scan(match="*")
        except Exception as exc:
            logger.warning("Orphaned org cache Redis scan failed: %s", exc)
            return {}, str(exc)

        by_tenant: dict[str, list[str]] = {}
        for key in keys or []:
            if not self._is_cache_key(key):
                continue
            try:
                raw = await redis_service.get(key)
            except Exception:
                continue
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            tenant_id = payload.get("tenant_id")
            if not isinstance(tenant_id, str) or not tenant_id.startswith(
                ORG_TENANT_PREFIX
            ):
                continue
            by_tenant.setdefault(tenant_id, []).append(key)
        return by_tenant, None

    @staticmethod
    def _is_cache_key(key: Any) -> bool:
        return (
            isinstance(key, str)
            and len(key) == 64
            and all(ch in _SHA256_HEX_CHARS for ch in key)
        )

    async def run(
        self,
        *,
        dry_run: bool = True,
        llm_cache_service: Any = None,
        redis_service: Any = None,
    ) -> OrphanedOrgCacheCleanupResponse:
        """Purge cache entries belonging to deleted organisations.

        ``dry_run`` reports what would be removed without touching either cache
        layer. If the live-organisation lookup fails, the sweep aborts before
        any deletion so active tenants can never be misclassified.
        """
        live_tenants = self._live_org_tenant_ids()

        vector_tenants: set[str] = set()
        vector_cache_error: str | None = None
        if llm_cache_service is None:
            vector_cache_error = "vector_cache_service_unavailable"
        else:
            list_tenant_ids = getattr(llm_cache_service, "list_tenant_ids", None)
            if list_tenant_ids is None:
                vector_cache_error = "list_tenant_ids_unsupported"
            else:
                try:
                    vector_tenants = set(
                        await asyncio.to_thread(
                            list_tenant_ids, prefix=ORG_TENANT_PREFIX
                        )
                        or set()
                    )
                except Exception as exc:
                    vector_cache_error = str(exc)
                    logger.warning(
                        "Orphaned org cache vector tenant enumeration failed: %s",
                        exc,
                    )

        redis_keys_by_tenant, redis_scan_error = await self._discover_redis_cache_keys(
            redis_service
        )
        redis_tenants = set(redis_keys_by_tenant)
        orphan_tenants = sorted((vector_tenants | redis_tenants) - live_tenants)

        results: list[OrphanedOrgCacheTenantResult] = []
        for tenant_id in orphan_tenants:
            extra_keys = redis_keys_by_tenant.get(tenant_id, [])
            (
                redis_deleted,
                redis_errors,
                qdrant_matched,
                qdrant_deleted,
                qdrant_error,
            ) = await self._retention.erase_tenant_cache(
                tenant_id=tenant_id,
                dry_run=dry_run,
                llm_cache_service=llm_cache_service,
                redis_service=redis_service,
                extra_redis_keys=extra_keys,
            )
            results.append(
                OrphanedOrgCacheTenantResult(
                    tenant_id=tenant_id,
                    qdrant_matched=qdrant_matched,
                    qdrant_deleted=qdrant_deleted,
                    redis_matched=len(extra_keys),
                    redis_deleted=redis_deleted,
                    redis_errors=redis_errors,
                    qdrant_error=qdrant_error,
                )
            )

        logger.info(
            "Orphaned organisation cache cleanup (%s): live=%d orphans=%d "
            "vector_error=%s redis_error=%s",
            "dry run" if dry_run else "applied",
            len(live_tenants),
            len(orphan_tenants),
            vector_cache_error,
            redis_scan_error,
        )
        return OrphanedOrgCacheCleanupResponse(
            dry_run=dry_run,
            live_organizations=len(live_tenants),
            orphaned_tenants=results,
            vector_cache_error=vector_cache_error,
            redis_scan_error=redis_scan_error,
        )

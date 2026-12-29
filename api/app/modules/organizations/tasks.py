"""Celery beat task for orphaned-organisation cache cleanup."""

from __future__ import annotations

import logging
from typing import Any

from app.core.dependencies import DependencyContainer
from app.modules.organizations.organizations_cache_cleanup_service import (
    OrganizationCacheCleanupService,
)
from app.worker.celery_app import celery_app, run_async

logger = logging.getLogger(__name__)


async def _cleanup_async(*, dry_run: bool) -> dict[str, Any]:
    # Resolve the cache backend even when serving cache layers are disabled:
    # stale entries from a previously enabled layer still need cleanup.
    llm_cache_service = DependencyContainer.get_llm_cache_collection_service()
    redis_service = await DependencyContainer.get_redis_service(ping=False)
    result = await OrganizationCacheCleanupService().run(
        dry_run=dry_run,
        llm_cache_service=llm_cache_service,
        redis_service=redis_service,
    )
    return result.model_dump()


def execute_cleanup_orphaned_organization_cache_job(
    *, dry_run: bool = False
) -> dict[str, Any]:
    try:
        return run_async(_cleanup_async(dry_run=dry_run))
    except Exception:
        logger.exception("Failed to clean up orphaned organisation cache")
        return {"error": "orphaned_organization_cache_cleanup_failed"}


@celery_app.task(name="cleanup_orphaned_organization_cache")
def cleanup_orphaned_organization_cache() -> dict[str, Any]:
    return execute_cleanup_orphaned_organization_cache_job(dry_run=False)

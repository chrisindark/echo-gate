"""Admin trigger for orphaned-organisation cache cleanup.

The same sweep runs on Celery beat; this route lets an operator run it on
demand (dry-run by default) using an admin key with ``cache:write``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.core.dependencies import (
    DependencyContainer,
    get_llm_router_service,
    get_redis_service,
)
from app.core.guards import require_admin_scope
from app.core.responses import BaseAPIResponse
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.organizations.organizations_cache_cleanup_service import (
    OrganizationCacheCleanupService,
)
from app.modules.organizations.organizations_schema import (
    OrphanedOrgCacheCleanupRequest,
    OrphanedOrgCacheCleanupResponse,
)

api_v1_router = APIRouter(
    prefix="/api/v1/admin/organizations", tags=["Organizations (Admin)"]
)

RequireCacheWrite = require_admin_scope("cache:write")


@api_v1_router.post(
    "/orphaned-cache/cleanup",
    response_model=BaseAPIResponse[OrphanedOrgCacheCleanupResponse],
    summary="Purge cache entries belonging to deleted organisations",
)
async def cleanup_orphaned_organization_cache(
    body: OrphanedOrgCacheCleanupRequest | None = None,
    _identity: AdminKeyIdentity = Depends(RequireCacheWrite),
    router=Depends(get_llm_router_service),
    redis_service=Depends(get_redis_service),
):
    """Run the orphaned-org cache sweep manually (dry-run by default)."""
    dry_run = body.dry_run if body is not None else True
    cache_service = getattr(router, "llm_cache_service", None)
    if cache_service is None:
        try:
            cache_service = DependencyContainer.get_llm_cache_collection_service()
        except Exception:
            cache_service = None
    try:
        result = await OrganizationCacheCleanupService().run(
            dry_run=dry_run,
            llm_cache_service=cache_service,
            redis_service=redis_service,
        )
        return BaseAPIResponse.success_response(result)
    except Exception:
        raise HTTPException(
            status_code=503, detail="Orphaned organisation cache cleanup failed."
        ) from None

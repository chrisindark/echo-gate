import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import HTTPException

from app.core.config import config
from app.core.metrics import record_quota_rejection

logger = logging.getLogger(__name__)


class BulkheadLimitExceededException(HTTPException):
    def __init__(self, message: str, retry_after: int = 1):
        record_quota_rejection("concurrency")
        super().__init__(
            status_code=429,
            detail=message,
            headers={"Retry-After": str(retry_after)},
        )


class BulkheadManager:
    """Manages concurrent in-flight requests across the gateway and per provider.

    Enforces bulkheads so a slow or stalling upstream provider cannot consume all
    gateway resources or starve requests intended for other providers. A
    per-tenant cap (from ``max_concurrency`` on a quota rule) additionally
    prevents any single tenant from exhausting the global or provider
    bulkheads, preserving fail-open semantics: a tenant cap sheds with 429 and
    never strands a permit for other tenants.
    """

    def __init__(
        self,
        global_max_concurrency: int | None = None,
        provider_max_concurrency: int | None = None,
    ) -> None:
        self._global_max = global_max_concurrency
        self._provider_max = provider_max_concurrency
        self._global_semaphore: asyncio.Semaphore | None = None
        self._global_limit: int | None = None
        self._provider_semaphores: dict[str, asyncio.Semaphore] = {}
        self._tenant_semaphores: dict[str, asyncio.Semaphore] = {}
        self._tenant_limits: dict[str, int] = {}
        self._active_global: int = 0
        self._active_per_provider: dict[str, int] = {}
        self._active_per_tenant: dict[str, int] = {}

    def _get_global_limit(self) -> int:
        if self._global_max is not None:
            return self._global_max
        return getattr(config, "GLOBAL_MAX_CONCURRENCY", 100)

    def _get_provider_limit(self) -> int:
        if self._provider_max is not None:
            return self._provider_max
        return getattr(config, "PROVIDER_MAX_CONCURRENCY", 25)

    def _ensure_global_semaphore(self) -> asyncio.Semaphore:
        limit = self._get_global_limit()
        if self._global_semaphore is None or self._global_limit != limit:
            self._global_semaphore = asyncio.Semaphore(limit)
            self._global_limit = limit
        return self._global_semaphore

    def _get_provider_semaphore(self, service_name: str) -> asyncio.Semaphore:
        normalized = service_name.strip().lower()
        limit = self._get_provider_limit()
        if normalized not in self._provider_semaphores:
            self._provider_semaphores[normalized] = asyncio.Semaphore(limit)
        return self._provider_semaphores[normalized]

    @property
    def active_global_count(self) -> int:
        return self._active_global

    def active_provider_count(self, service_name: str) -> int:
        return self._active_per_provider.get(service_name.strip().lower(), 0)

    def active_tenant_count(self, tenant_id: str) -> int:
        return self._active_per_tenant.get(tenant_id, 0)

    @asynccontextmanager
    async def acquire(
        self,
        service_name: str,
        timeout: float = 0.0,
        tenant_id: str | None = None,
        max_concurrency: int | None = None,
    ) -> AsyncGenerator[None, None]:
        """Acquire global, provider, and optionally per-tenant concurrency permits.

        If any limit is reached and cannot be acquired within timeout, raises
        BulkheadLimitExceededException (HTTP 429). Permits are always released
        on success, failure, fallback, shed, or cancellation via the finally
        blocks.
        """
        global_sem = self._ensure_global_semaphore()
        provider_sem = self._get_provider_semaphore(service_name)
        normalized = service_name.strip().lower()

        # Per-tenant semaphore: only created when a cap is configured for this
        # tenant. Lazily initialized so tenants without a cap never touch it.
        tenant_sem: asyncio.Semaphore | None = None
        tenant_acquired = False
        if tenant_id and max_concurrency is not None:
            tenant_sem = self._get_tenant_semaphore(tenant_id, max_concurrency)

        # Try to acquire global permit
        global_acquired = False
        try:
            if timeout <= 0.0:
                # Immediate non-blocking check
                if global_sem.locked():
                    raise BulkheadLimitExceededException(
                        "Global gateway concurrency limit reached. Load shedding active."
                    )
                await global_sem.acquire()
            else:
                try:
                    await asyncio.wait_for(global_sem.acquire(), timeout=timeout)
                except TimeoutError:
                    raise BulkheadLimitExceededException(
                        "Global gateway concurrency limit reached. Load shedding active."
                    )
            global_acquired = True
            self._active_global += 1

            # Try to acquire tenant permit (before provider so a saturated
            # tenant sheds without touching provider capacity).
            if tenant_sem is not None:
                if timeout <= 0.0:
                    if tenant_sem.locked():
                        raise BulkheadLimitExceededException(
                            f"Concurrency limit reached for tenant '{tenant_id}'. Load shedding active."
                        )
                    await tenant_sem.acquire()
                else:
                    try:
                        await asyncio.wait_for(tenant_sem.acquire(), timeout=timeout)
                    except TimeoutError:
                        raise BulkheadLimitExceededException(
                            f"Concurrency limit reached for tenant '{tenant_id}'. Load shedding active."
                        )
                tenant_acquired = True
                self._active_per_tenant[tenant_id] = (
                    self._active_per_tenant.get(tenant_id, 0) + 1
                )

            # Try to acquire provider permit
            provider_acquired = False
            try:
                if timeout <= 0.0:
                    if provider_sem.locked():
                        raise BulkheadLimitExceededException(
                            f"Concurrency limit reached for provider '{normalized}'. Upstream bulkhead saturated."
                        )
                    await provider_sem.acquire()
                else:
                    try:
                        await asyncio.wait_for(provider_sem.acquire(), timeout=timeout)
                    except TimeoutError:
                        raise BulkheadLimitExceededException(
                            f"Concurrency limit reached for provider '{normalized}'. Upstream bulkhead saturated."
                        )
                provider_acquired = True
                self._active_per_provider[normalized] = (
                    self._active_per_provider.get(normalized, 0) + 1
                )

                yield

            finally:
                if provider_acquired:
                    self._active_per_provider[normalized] = max(
                        0, self._active_per_provider.get(normalized, 1) - 1
                    )
                    provider_sem.release()
                if tenant_acquired:
                    self._active_per_tenant[tenant_id] = max(
                        0, self._active_per_tenant.get(tenant_id, 1) - 1
                    )
                    tenant_sem.release()
        finally:
            if global_acquired:
                self._active_global = max(0, self._active_global - 1)
                global_sem.release()

    def _get_tenant_semaphore(
        self, tenant_id: str, max_concurrency: int
    ) -> asyncio.Semaphore:
        """Return a semaphore for ``tenant_id``, recreating it when the limit changes.

        Recreate only when there is no in-flight work for the tenant, so a limit
        change does not strand permits held by active requests.
        """
        existing = self._tenant_semaphores.get(tenant_id)
        existing_limit = self._tenant_limits.get(tenant_id)
        if existing is None or existing_limit != max_concurrency:
            active = self._active_per_tenant.get(tenant_id, 0)
            if existing is None or active == 0:
                self._tenant_semaphores[tenant_id] = asyncio.Semaphore(max_concurrency)
                self._tenant_limits[tenant_id] = max_concurrency
                return self._tenant_semaphores[tenant_id]
        return existing

    def reset(self) -> None:
        self._global_semaphore = None
        self._provider_semaphores.clear()
        self._tenant_semaphores.clear()
        self._tenant_limits.clear()
        self._active_global = 0
        self._active_per_provider.clear()
        self._active_per_tenant.clear()


bulkhead_manager = BulkheadManager()

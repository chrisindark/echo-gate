"""Admin CRUD & hot-path resolution for per-tenant model allowlists (Phase 8.3).

Admin mutations and cross-tenant reads run inside ``system_rls_context()`` and
require an authenticated :class:`AdminKeyIdentity`. Runtime serving lookups read
under the caller's tenant context with a short-lived in-memory TTL cache.

The effective model set for a tenant is:
  * the global registry (``DynamicModelRegistry`` defaults + ``ALLOWED_MODELS_JSON``)
    when the tenant has no allowlist rows, or
  * the intersection of the global registry and the tenant's active allowlist
    rows when rows exist.

Aliases resolve within the allowed set: an alias is usable only when at least
one of its targets is both allowed and enabled.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.core.rls import (
    ANONYMOUS_TENANT,
    get_rls_context,
    rls_context,
    system_rls_context,
)
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.llm.model_registry import model_registry
from app.modules.tenant_policy.tenant_model_allowlist_model import TenantModelAllowlist
from app.modules.tenant_policy.tenant_model_allowlist_schema import (
    EffectiveModelSet,
    TenantModelAllowlistCreate,
    TenantModelAllowlistUpdate,
)

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 15.0
_NEGATIVE_CACHE_TTL_SECONDS = 5.0


class TenantModelAllowlistService:
    """Resolves and manages per-tenant model allowlists."""

    def __init__(
        self,
        session_factory: SessionFactory | Session | None = None,
        session_factory_read: SessionFactory | Session | None = None,
        db_session: Session | None = None,
    ) -> None:
        if isinstance(session_factory, Session):
            db_session = session_factory
            session_factory = None
        if isinstance(session_factory_read, Session):
            db_session = session_factory_read
            session_factory_read = None

        if session_factory is None and db_session is None:
            session_factory = SessionLocal
        if session_factory_read is None and db_session is None:
            session_factory_read = session_factory

        self._session_factory: SessionFactory | None = session_factory
        self._session_factory_read: SessionFactory | None = session_factory_read
        self._db_session = db_session

        # tenant_id -> (expires_monotonic, dict[service, set[model]] | None)
        self._cache: dict[str, tuple[float, dict[str, set[str]] | None]] = {}
        self._cache_lock = threading.Lock()

    # ── session helpers ──────────────────────────────────────────────────────

    @contextmanager
    def _get_admin_session(self, admin: AdminKeyIdentity) -> Generator[Any, None, None]:
        if not isinstance(admin, AdminKeyIdentity):
            raise ValueError(
                "TenantModelAllowlistService admin operations enter "
                "system_rls_context(); a resolved AdminKeyIdentity is required."
            )
        with system_rls_context():
            if self._db_session is not None:
                yield self._db_session
            elif self._session_factory is not None:
                with self._session_factory() as session:
                    yield session
            else:
                with SessionLocal() as session:
                    yield session

    @contextmanager
    def _get_runtime_session(self, tenant_id: str) -> Generator[Any, None, None]:
        ctx = get_rls_context()
        rls_cm = (
            nullcontext()
            if (ctx.system or ctx.tenant_id == tenant_id)
            else rls_context(tenant_id=tenant_id)
        )
        with rls_cm:
            if self._db_session is not None:
                yield self._db_session
            elif self._session_factory_read is not None:
                with self._session_factory_read() as session:
                    yield session
            elif self._session_factory is not None:
                with self._session_factory() as session:
                    yield session
            else:
                with SessionLocal() as session:
                    yield session

    # ── public API ───────────────────────────────────────────────────────────

    def invalidate_cache(self, tenant_id: str | None = None) -> None:
        with self._cache_lock:
            if tenant_id is None:
                self._cache.clear()
            else:
                self._cache.pop(tenant_id.strip() or ANONYMOUS_TENANT, None)

    def get_effective_model_set(self, tenant_id: str | None) -> EffectiveModelSet:
        """Resolve the effective model set for ``tenant_id`` (cached)."""
        resolved_tenant = (tenant_id or "").strip() or ANONYMOUS_TENANT
        now = time.monotonic()

        with self._cache_lock:
            cached = self._cache.get(resolved_tenant)
            if cached is not None and cached[0] > now:
                return EffectiveModelSet(
                    tenant_id=resolved_tenant,
                    allowed_models={
                        svc: sorted(models) for svc, models in cached[1].items()
                    },
                    source="tenant" if cached[1] is not None else "global",
                )

        snapshot: dict[str, set[str]] | None = None
        source = "global"
        try:
            with self._get_runtime_session(resolved_tenant) as session:
                rows = list(
                    session.execute(
                        select(TenantModelAllowlist).where(
                            TenantModelAllowlist.tenant_id == resolved_tenant,
                            TenantModelAllowlist.is_active.is_(True),
                        )
                    )
                    .scalars()
                    .all()
                )
            if rows:
                source = "tenant"
                tenant_models: dict[str, set[str]] = {}
                for row in rows:
                    tenant_models.setdefault(row.service.strip().lower(), set()).add(
                        row.model.strip()
                    )
                snapshot = tenant_models
        except Exception:
            logger.debug(
                "Failed to resolve tenant model allowlist for %s",
                resolved_tenant,
                exc_info=True,
            )

        if snapshot is None:
            # No tenant rows: fall back to the global registry.
            snapshot = {
                svc: set(models)
                for svc, models in model_registry.get_allowed_models_dict().items()
            }

        # Intersect tenant allowlist with the global registry so a tenant can
        # never access a model that isn't globally available.
        effective: dict[str, set[str]] = {}
        for svc, allowed in snapshot.items():
            global_models = set(model_registry.get_allowed_models(svc))
            intersected = allowed & global_models
            if intersected:
                effective[svc] = intersected

        ttl = _CACHE_TTL_SECONDS if effective else _NEGATIVE_CACHE_TTL_SECONDS
        with self._cache_lock:
            self._cache[resolved_tenant] = (now + ttl, dict(effective))

        return EffectiveModelSet(
            tenant_id=resolved_tenant,
            allowed_models={svc: sorted(models) for svc, models in effective.items()},
            source=source,
        )

    def is_model_allowed(self, tenant_id: str | None, service: str, model: str) -> bool:
        """Return True when ``model`` is in the tenant's effective set for ``service``."""
        effective = self.get_effective_model_set(tenant_id)
        norm_svc = service.strip().lower()
        return model.strip() in effective.allowed_models.get(norm_svc, set())

    def is_alias_usable(self, tenant_id: str | None, alias: str) -> bool:
        """Return True when an alias has at least one allowed+enabled target."""
        targets = model_registry.get_alias_targets(alias)
        if not targets:
            return False
        return any(
            self.is_model_allowed(tenant_id, t.service, t.model)
            and model_registry.is_model_enabled(t.service, t.model)
            for t in targets
        )

    # ── Admin CRUD ───────────────────────────────────────────────────────────

    def list_allowlist(
        self,
        admin: AdminKeyIdentity,
        *,
        skip: int = 0,
        limit: int = 100,
        tenant_id: str | None = None,
        service: str | None = None,
        is_active: bool | None = None,
    ) -> tuple[list[TenantModelAllowlist], int]:
        with self._get_admin_session(admin) as session:
            filters = []
            if tenant_id is not None:
                filters.append(TenantModelAllowlist.tenant_id == tenant_id.strip())
            if service is not None:
                filters.append(TenantModelAllowlist.service == service.strip().lower())
            if is_active is not None:
                filters.append(TenantModelAllowlist.is_active.is_(is_active))

            total = session.execute(
                select(func.count()).select_from(TenantModelAllowlist).where(*filters)
            ).scalar_one()

            items = list(
                session.execute(
                    select(TenantModelAllowlist)
                    .where(*filters)
                    .order_by(
                        TenantModelAllowlist.tenant_id,
                        TenantModelAllowlist.service,
                        TenantModelAllowlist.model,
                    )
                    .offset(skip)
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return items, int(total)

    def get_allowlist_entry(
        self, tenant_id: str, service: str, model: str, admin: AdminKeyIdentity
    ) -> TenantModelAllowlist | None:
        clean_tenant = tenant_id.strip()
        with self._get_admin_session(admin) as session:
            return session.execute(
                select(TenantModelAllowlist).where(
                    TenantModelAllowlist.tenant_id == clean_tenant,
                    TenantModelAllowlist.service == service.strip().lower(),
                    TenantModelAllowlist.model == model.strip(),
                )
            ).scalar_one_or_none()

    def create_allowlist_entry(
        self,
        data: TenantModelAllowlistCreate,
        admin: AdminKeyIdentity,
    ) -> TenantModelAllowlist:
        clean_tenant = data.tenant_id.strip()
        service = data.service.strip().lower()
        model = data.model.strip()

        with self._get_admin_session(admin) as session:
            record = session.execute(
                select(TenantModelAllowlist).where(
                    TenantModelAllowlist.tenant_id == clean_tenant,
                    TenantModelAllowlist.service == service,
                    TenantModelAllowlist.model == model,
                )
            ).scalar_one_or_none()

            if record is not None:
                record.is_active = True
            else:
                record = TenantModelAllowlist(
                    tenant_id=clean_tenant,
                    service=service,
                    model=model,
                    is_active=True,
                )
                session.add(record)

            session.commit()
            session.refresh(record)

        self.invalidate_cache(clean_tenant)
        return record

    def update_allowlist_entry(
        self,
        tenant_id: str,
        service: str,
        model: str,
        data: TenantModelAllowlistUpdate,
        admin: AdminKeyIdentity,
    ) -> TenantModelAllowlist | None:
        record = self.get_allowlist_entry(tenant_id, service, model, admin)
        if record is None:
            return None
        record.is_active = data.is_active
        with self._get_admin_session(admin) as session:
            session.add(record)
            session.commit()
            session.refresh(record)
        self.invalidate_cache(tenant_id)
        return record

    def delete_allowlist_entry(
        self, tenant_id: str, service: str, model: str, admin: AdminKeyIdentity
    ) -> bool:
        record = self.get_allowlist_entry(tenant_id, service, model, admin)
        if record is None:
            return False
        with self._get_admin_session(admin) as session:
            session.delete(record)
            session.commit()
        self.invalidate_cache(tenant_id)
        return True


tenant_model_allowlist_service = TenantModelAllowlistService()

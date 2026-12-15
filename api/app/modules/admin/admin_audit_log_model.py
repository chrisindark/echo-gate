"""Append-only audit trail for privileged (admin-guarded) actions.

One row per successful mutating request that presented a valid admin key,
written by :class:`app.modules.admin.admin_audit_middleware.AdminAuditMiddleware`
after the response completes. Rows carry only operational metadata — actor
admin-key id, action (method + route template), target (concrete request
path), correlation/request id, timestamp — never prompt/response text and
never secret material (keys travel in headers/bodies, which this table
never sees).

This is a *global* table (no ``tenant_id``), like ``admin_api_keys``: the
actor is a cross-tenant operator credential, so rows are not partitioned by
tenant. RLS is enabled with a permissive policy for the application role
(access control happens at the API layer via the ``audit:read`` scope), but
the application role is granted only ``SELECT``/``INSERT`` — append-only is
enforced by privilege, not just by convention. There is deliberately no
``updated_at`` column and no update/delete code path.
"""

from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.core.database import Base


class AdminAuditLog(Base):
    """One privileged admin action, recorded after it succeeded."""

    __tablename__ = "admin_audit_log"

    id = Column(Integer, primary_key=True, index=True)
    # ``admin_api_keys.id`` of the acting operator key. Nullable so a future
    # trusted system action (retention sweep, erasure) can be recorded with a
    # NULL actor instead of a fabricated one.
    actor_admin_key_id = Column(Integer, index=True, nullable=True)
    # ``"{METHOD} {route_template}"`` e.g. ``POST /api/v1/admin/llm-quota/``.
    action = Column(String(255), nullable=False, index=True)
    # Concrete request path (path parameters resolved), e.g.
    # ``/api/v1/admin/tenant-policies/acme``. Paths never contain secrets.
    target = Column(String(512), nullable=False)
    # Correlation id for the request (``X-Correlation-ID``), when present.
    request_id = Column(String(64), nullable=True, index=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )

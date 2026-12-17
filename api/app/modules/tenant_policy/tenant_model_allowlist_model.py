"""SQLAlchemy model for admin-managed per-tenant model allowlists.

Row-Level Security restricts direct non-system reads to the active tenant
context; admin operations enter ``system_rls_context()``.
"""

from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, UniqueConstraint

from app.core.database import Base


class TenantModelAllowlist(Base):
    """Per-tenant allowed models per provider.

    When a tenant has at least one active allowlist row, the effective model set
    is the intersection of the global registry and the tenant's allowed rows.
    Tenants with no rows fall back to the global registry.
    """

    __tablename__ = "tenant_model_allowlist"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    tenant_id = Column(String(100), nullable=False, index=True)
    service = Column(String(50), nullable=False, index=True)
    model = Column(String(200), nullable=False, index=True)
    is_active = Column(Boolean, nullable=False, default=True, index=True)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "service", "model", name="uq_tenant_model_allowlist_scope"
        ),
    )

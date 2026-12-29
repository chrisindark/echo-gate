from datetime import UTC, datetime

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.core.database import Base


class Organization(Base):
    """Organisation workspace mapped to its own isolated ``tenant_id``.

    This table is intentionally not partitioned by ``app.current_tenant`` RLS:
    membership resolution happens *before* the request knows which organisation
    ``tenant_id`` to bind. RLS is enabled with an explicit application-role
    policy created by the migration; every downstream data table (API keys,
    BYOK credentials, usage, quotas, conversations, cache) continues to
    isolate by ``tenant_id`` with zero schema changes.
    """

    __tablename__ = "organizations"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(String(100), unique=True, index=True, nullable=False)
    name = Column(String(120), nullable=False)
    slug = Column(String(120), unique=True, index=True, nullable=True)
    created_by_user_id = Column(String(100), index=True, nullable=False)

    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    members = relationship(
        "OrganizationMember",
        back_populates="organization",
        cascade="all, delete-orphan",
    )


class OrganizationMember(Base):
    """Membership linking a Supabase user (``user_id``) to an organisation.

    ``scopes`` stores a comma-separated list of org-scoped permissions (for
    example ``keys:read,keys:write,quota:read`` or ``org:*``). These scopes
    are strictly scoped to this organisation and never grant cross-tenant
    ``AdminApiKey`` access.
    """

    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint("org_id", "user_id", name="uq_org_member_org_user"),
    )

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(
        Integer,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id = Column(String(100), index=True, nullable=False)
    email = Column(String(255), nullable=True)
    scopes = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default="active", index=True)
    invited_by_user_id = Column(String(100), nullable=True)

    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    organization = relationship("Organization", back_populates="members")

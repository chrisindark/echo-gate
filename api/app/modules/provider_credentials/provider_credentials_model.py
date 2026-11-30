from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, LargeBinary, String

from app.core.database import Base


class ProviderCredential(Base):
    """An encrypted, recoverable upstream credential owned by one tenant.

    Unlike ``api_keys`` this secret must be replayed to the provider, so it is
    encrypted rather than hashed. The table is under real tenant RLS: it is
    resolved only after a gateway key has established tenant context.
    """

    __tablename__ = "provider_credentials"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(String(100), index=True, nullable=False)
    provider = Column(String(50), nullable=False)
    label = Column(String(100), nullable=False)

    key_suffix = Column(String(4), nullable=False)
    # Duplicate detection only — never an authentication factor.
    fingerprint = Column(String(64), index=True, nullable=False)
    ciphertext = Column(LargeBinary, nullable=False)
    nonce = Column(LargeBinary, nullable=False)
    key_version = Column(Integer, nullable=False)

    is_active = Column(Boolean, default=True, nullable=False, index=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    last_used_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

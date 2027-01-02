from datetime import UTC, datetime

from sqlalchemy import JSON, Column, DateTime, Integer, String, UniqueConstraint

from app.core.database import Base


class IdempotencyKey(Base):
    """Postgres-backed idempotency record (no-Redis fallback path).

    Identity is the unique ``(owner_hash, key_hash)`` pair (SHA-256 of the
    owner namespace and the ``Idempotency-Key`` header). Expired rows are
    ignored on lookup and atomically re-claimed by the claim upsert.
    """

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint(
            "owner_hash", "key_hash", name="uq_idempotency_keys_owner_key"
        ),
    )

    id = Column(Integer, primary_key=True)
    owner_hash = Column(String(64), nullable=False)
    key_hash = Column(String(64), nullable=False)
    request_hash = Column(String(64), nullable=False)
    state = Column(String(20), nullable=False)
    status_code = Column(Integer, nullable=True)
    body = Column(JSON, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)

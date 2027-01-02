from datetime import UTC, datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Integer, String

from app.core.database import Base


class LlmQuotaRule(Base):
    __tablename__ = "llm_quota_rules"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    provider = Column(String(50), nullable=True, index=True)  # e.g. openai, ollama
    model = Column(String(100), nullable=True, index=True)  # e.g. gpt-4
    user_id = Column(String(100), nullable=True, index=True)
    tenant_id = Column(String(100), nullable=True, index=True)

    max_rpm = Column(Integer, nullable=True)  # Requests Per Minute
    max_tpm = Column(Integer, nullable=True)  # Tokens Per Minute
    max_concurrency = Column(Integer, nullable=True)  # Max in-flight requests

    is_active = Column(Boolean, default=True)


class LlmQuotaCounter(Base):
    """Postgres-backed counter used when Redis is unavailable.

    One row per ``counter_key`` (the same ``rpm:``/``tpm:`` key shape Redis
    uses). ``expires_at`` is the end of the fixed 60-second window; the atomic
    upsert resets ``count`` once the window has expired.
    """

    __tablename__ = "llm_quota_counters"

    counter_key = Column(String(512), primary_key=True)
    window_start = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    count = Column(BigInteger, nullable=False, default=0)
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )

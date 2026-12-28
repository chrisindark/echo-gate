"""Dead-letter store for exhausted or permanently rejected webhook deliveries.

Rows are operational metadata and the already-sanitized event body. The table
is global (not tenant-scoped), like ``admin_audit_log``: webhook destinations
are deployment configuration, and operators inspect failures across tenants.
No credential material or prompt/response text is stored; ``api/app/core/events.py``
sanitizes the event before delivery and therefore before dead-lettering.
"""

from datetime import UTC, datetime

from sqlalchemy import JSON, Column, DateTime, Integer, String, Text

from app.core.database import Base


class WebhookDeadLetter(Base):
    __tablename__ = "webhook_dead_letters"

    id = Column(Integer, primary_key=True, index=True)
    delivery_id = Column(String(64), nullable=False, index=True)
    event_type = Column(String(100), nullable=False, index=True)
    # The exact sanitized event body that was POSTed ({"type","ts","payload"}).
    event = Column(JSON, nullable=False)
    # The inner operational payload, duplicated for convenient inspection.
    payload = Column(JSON, nullable=False)
    webhook_url = Column(String(512), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_status_code = Column(Integer, nullable=True)
    last_error = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    failed_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )

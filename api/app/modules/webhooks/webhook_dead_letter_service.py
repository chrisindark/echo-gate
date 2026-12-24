"""Persistence and inspection for exhausted webhook deliveries.

Writes are fail-open and best-effort: a dead-letter persistence failure is
logged by the caller and never propagates back into event emission. Reads are
admin-scoped and require a resolved :class:`AdminKeyIdentity` from the admin
guard (defense in depth against mis-wired dependencies).
"""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.admin.admin_audit_log_service import UnauthenticatedAdminAccessError
from app.modules.webhooks.webhook_dead_letter_model import WebhookDeadLetter


class WebhookDeadLetterService:
    def __init__(
        self,
        session_factory: SessionFactory | Session | None = None,
        db_session: Session | None = None,
    ) -> None:
        if isinstance(session_factory, Session):
            db_session = session_factory
            session_factory = None
        if session_factory is None and db_session is None:
            session_factory = SessionLocal
        self._session_factory: SessionFactory | None = session_factory
        self._db_session: Session | None = db_session

    @contextmanager
    def _get_session(self) -> Generator[Session, None, None]:
        if self._db_session is not None:
            yield self._db_session
        elif self._session_factory is not None:
            with self._session_factory() as session:
                yield session
        else:
            with SessionLocal() as session:
                yield session

    def record(
        self,
        *,
        delivery_id: str,
        event_type: str,
        payload: dict[str, Any],
        event: dict[str, Any] | None = None,
        attempts: int,
        last_status_code: int | None = None,
        last_error: str | None = None,
        webhook_url: str | None = None,
    ) -> WebhookDeadLetter:
        """Persist one exhausted delivery (already sanitized by the event bus)."""
        row = WebhookDeadLetter(
            delivery_id=delivery_id,
            event_type=event_type,
            event=event or {"type": event_type, "payload": payload},
            payload=payload,
            webhook_url=webhook_url,
            attempts=attempts,
            last_status_code=last_status_code,
            last_error=last_error,
        )
        with self._get_session() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    def list_dead_letters(
        self,
        admin: AdminKeyIdentity,
        *,
        skip: int = 0,
        limit: int = 100,
        event_type: str | None = None,
        delivery_id: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> tuple[list[WebhookDeadLetter], int]:
        if not isinstance(admin, AdminKeyIdentity):
            raise UnauthenticatedAdminAccessError(
                "WebhookDeadLetterService requires a resolved AdminKeyIdentity "
                f"from AdminApiKeyGuard; got {type(admin).__name__}."
            )
        filters = []
        if event_type is not None:
            filters.append(WebhookDeadLetter.event_type == event_type)
        if delivery_id is not None:
            filters.append(WebhookDeadLetter.delivery_id == delivery_id)
        if created_from is not None:
            filters.append(WebhookDeadLetter.created_at >= created_from)
        if created_to is not None:
            filters.append(WebhookDeadLetter.created_at <= created_to)
        with self._get_session() as session:
            total = session.scalar(
                select(func.count()).select_from(WebhookDeadLetter).where(*filters)
            )
            rows = session.scalars(
                select(WebhookDeadLetter)
                .where(*filters)
                .order_by(WebhookDeadLetter.id.desc())
                .offset(skip)
                .limit(limit)
            ).all()
        return list(rows), int(total or 0)

    def get_dead_letter(
        self, admin: AdminKeyIdentity, dead_letter_id: int
    ) -> WebhookDeadLetter | None:
        if not isinstance(admin, AdminKeyIdentity):
            raise UnauthenticatedAdminAccessError(
                "WebhookDeadLetterService requires a resolved AdminKeyIdentity "
                f"from AdminApiKeyGuard; got {type(admin).__name__}."
            )
        with self._get_session() as session:
            return session.get(WebhookDeadLetter, dead_letter_id)


webhook_dead_letter_service = WebhookDeadLetterService()


def get_webhook_dead_letter_service() -> WebhookDeadLetterService:
    return webhook_dead_letter_service

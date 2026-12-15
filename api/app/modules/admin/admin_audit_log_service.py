"""Persistence for the admin audit trail.

Two operations exist, by design: :meth:`AdminAuditLogService.record`
(insert-only) and :meth:`AdminAuditLogService.list_logs` (read, requires a
resolved :class:`AdminKeyIdentity`). There is no update or delete method —
the table is append-only at the service layer, and the migration grants the
application role only ``SELECT``/``INSERT`` at the database layer.
"""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.admin.admin_audit_log_model import AdminAuditLog


class UnauthenticatedAdminAccessError(PermissionError):
    """Raised when a privileged audit read has no resolved admin identity."""


class AdminAuditLogService:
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
        actor_admin_key_id: int | None,
        action: str,
        target: str,
        request_id: str | None = None,
    ) -> AdminAuditLog:
        """Append one audit row. Callers (the middleware) treat failures as
        fail-open: a lost audit row is logged, never surfaced to the client."""
        row = AdminAuditLog(
            actor_admin_key_id=actor_admin_key_id,
            action=action,
            target=target,
            request_id=request_id,
        )
        with self._get_session() as session:
            session.add(row)
            session.commit()
            session.refresh(row)
        return row

    def list_logs(
        self,
        admin: AdminKeyIdentity,
        *,
        skip: int = 0,
        limit: int = 100,
        actor_admin_key_id: int | None = None,
        action: str | None = None,
        target_contains: str | None = None,
        request_id: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
    ) -> tuple[list[AdminAuditLog], int]:
        """List audit rows newest-first, with optional filters."""
        # Guard rail mirroring LlmQuotaRuleService: a mis-wired dependency
        # that resolves to something other than a guard-produced identity
        # must fail loudly instead of reading the cross-tenant audit trail.
        if not isinstance(admin, AdminKeyIdentity):
            raise UnauthenticatedAdminAccessError(
                "AdminAuditLogService requires a resolved AdminKeyIdentity "
                f"from AdminApiKeyGuard; got {type(admin).__name__}."
            )

        filters = []
        if actor_admin_key_id is not None:
            filters.append(AdminAuditLog.actor_admin_key_id == actor_admin_key_id)
        if action is not None:
            filters.append(AdminAuditLog.action == action)
        if target_contains is not None:
            filters.append(AdminAuditLog.target.contains(target_contains))
        if request_id is not None:
            filters.append(AdminAuditLog.request_id == request_id)
        if created_from is not None:
            filters.append(AdminAuditLog.created_at >= created_from)
        if created_to is not None:
            filters.append(AdminAuditLog.created_at <= created_to)

        with self._get_session() as session:
            total = session.scalar(
                select(func.count()).select_from(AdminAuditLog).where(*filters)
            )
            rows = session.scalars(
                select(AdminAuditLog)
                .where(*filters)
                .order_by(AdminAuditLog.id.desc())
                .offset(skip)
                .limit(limit)
            ).all()
        return list(rows), int(total or 0)


admin_audit_log_service = AdminAuditLogService()


def get_admin_audit_log_service() -> AdminAuditLogService:
    return admin_audit_log_service

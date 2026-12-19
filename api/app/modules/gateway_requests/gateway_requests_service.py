import logging
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.gateway_requests.gateway_requests_schema import (
    GatewayRequestLogCreate,
    GatewayRequestLogUpdate,
)

logger = logging.getLogger(__name__)


class GatewayRequestsService:
    _session_factory: SessionFactory | None
    _session_factory_read: SessionFactory | None
    _db_session: Session | None
    _db_session_read: Session | None

    def __init__(
        self,
        session_factory: SessionFactory | Session | None = None,
        session_factory_read: SessionFactory | Session | None = None,
        db_session: Session | None = None,
        db_session_read: Session | None = None,
    ):
        if isinstance(session_factory, Session):
            db_session = session_factory
            session_factory = None
        if isinstance(session_factory_read, Session):
            db_session_read = session_factory_read
            session_factory_read = None

        if session_factory is None and db_session is None:
            session_factory = SessionLocal
        if session_factory_read is None and db_session_read is None:
            session_factory_read = SessionLocal

        self._session_factory = session_factory
        self._session_factory_read = session_factory_read
        self._db_session = db_session
        self._db_session_read = db_session_read

    @contextmanager
    def _get_session(self) -> Generator[Session]:
        if self._db_session is not None:
            yield self._db_session
        elif self._session_factory is not None:
            with self._session_factory() as s:
                yield s
        else:
            with SessionLocal() as s:
                yield s

    @contextmanager
    def _get_read_session(self) -> Generator[Session]:
        if self._db_session_read is not None:
            yield self._db_session_read
        elif self._db_session is not None:
            yield self._db_session
        elif self._session_factory_read is not None:
            with self._session_factory_read() as s:
                yield s
        elif self._session_factory is not None:
            with self._session_factory() as s:
                yield s
        else:
            with SessionLocal() as s:
                yield s

    def log_request(self, log_data: GatewayRequestLogCreate) -> GatewayRequestLog:
        """Create a new gateway request log."""
        request_log = GatewayRequestLog(**log_data.model_dump(by_alias=False))
        with self._get_session() as s:
            try:
                s.add(request_log)
                s.commit()
                s.refresh(request_log)
                return request_log
            except Exception:
                logger.exception("Failed to create gateway request log")
                s.rollback()
                raise

    def get_request_log(self, log_id: int) -> GatewayRequestLog | None:
        """Get a specific request log by ID."""
        with self._get_read_session() as s:
            return (
                s.query(GatewayRequestLog)
                .filter(GatewayRequestLog.id == log_id)
                .first()
            )

    def get_request_log_by_hash(self, exact_hash: str) -> GatewayRequestLog | None:
        """Get a specific request log by exact hash."""
        with self._get_read_session() as s:
            return (
                s.query(GatewayRequestLog)
                .filter(GatewayRequestLog.exact_hash == exact_hash)
                .order_by(GatewayRequestLog.created_at.desc())
                .first()
            )

    def get_request_logs(
        self,
        skip: int = 0,
        limit: int = 100,
        tenant_id: str | None = None,
        user_id: str | None = None,
        routing_decision: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        search: str | None = None,
        min_latency_ms: int | None = None,
        max_latency_ms: int | None = None,
        evaluation_status: str | None = None,
        is_false_positive: bool | None = None,
        has_error: bool | None = None,
        request_id: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> tuple[list[GatewayRequestLog], int]:
        """Fetch a filtered, paginated list of request logs with total count."""
        try:
            with self._get_read_session() as s:
                query = s.query(GatewayRequestLog)

                if tenant_id:
                    query = query.filter(GatewayRequestLog.tenant_id == tenant_id)
                if user_id:
                    query = query.filter(GatewayRequestLog.user_id == user_id)
                if routing_decision:
                    query = query.filter(
                        GatewayRequestLog.routing_decision == routing_decision
                    )
                if provider:
                    query = query.filter(GatewayRequestLog.provider == provider)
                if model:
                    query = query.filter(GatewayRequestLog.model == model)
                if request_id:
                    query = query.filter(GatewayRequestLog.request_id == request_id)
                if evaluation_status:
                    query = query.filter(
                        GatewayRequestLog.evaluation_status == evaluation_status
                    )
                if is_false_positive is not None:
                    query = query.filter(
                        GatewayRequestLog.is_false_positive == is_false_positive
                    )
                if has_error is True:
                    query = query.filter(GatewayRequestLog.error_message.isnot(None))
                elif has_error is False:
                    query = query.filter(GatewayRequestLog.error_message.is_(None))
                if min_latency_ms is not None:
                    query = query.filter(GatewayRequestLog.latency_ms >= min_latency_ms)
                if max_latency_ms is not None:
                    query = query.filter(GatewayRequestLog.latency_ms <= max_latency_ms)
                if start_time:
                    query = query.filter(GatewayRequestLog.created_at >= start_time)
                if end_time:
                    query = query.filter(GatewayRequestLog.created_at <= end_time)
                if search:
                    pattern = f"%{search}%"
                    query = query.filter(
                        or_(
                            GatewayRequestLog.query_text.ilike(pattern),
                            GatewayRequestLog.response_text.ilike(pattern),
                            GatewayRequestLog.exact_hash.ilike(pattern),
                            GatewayRequestLog.model.ilike(pattern),
                            GatewayRequestLog.intent.ilike(pattern),
                        )
                    )

                total = query.count()
                items = (
                    query.order_by(GatewayRequestLog.created_at.desc())
                    .offset(skip)
                    .limit(limit)
                    .all()
                )
                return items, total
        except Exception:
            logger.exception("Failed to get gateway request logs")
            raise

    def get_pending_evaluations(self, limit: int = 50) -> list[GatewayRequestLog]:
        """Fetch pending requests for background evaluation."""
        try:
            with self._get_read_session() as s:
                return (
                    s.query(GatewayRequestLog)
                    .filter(GatewayRequestLog.evaluation_status == "PENDING")
                    .filter(
                        GatewayRequestLog.routing_decision.in_(
                            ["LLM", "QDRANT_SEMANTIC"]
                        )
                    )
                    .order_by(GatewayRequestLog.id.asc())
                    .limit(limit)
                    .all()
                )
        except Exception:
            logger.exception("Failed to get pending evaluations")
            raise

    def update_evaluation(
        self, log_id: int, update_data: GatewayRequestLogUpdate
    ) -> GatewayRequestLog | None:
        """Update a log after evaluation is complete."""
        with self._get_session() as s:
            request_log = (
                s.query(GatewayRequestLog)
                .filter(GatewayRequestLog.id == log_id)
                .first()
            )
            if not request_log:
                return None

            update_dict = update_data.model_dump(exclude_unset=True)
            for key, value in update_dict.items():
                setattr(request_log, key, value)

            try:
                s.commit()
                s.refresh(request_log)
                return request_log
            except Exception:
                logger.exception(f"Failed to update gateway request log {log_id}")
                s.rollback()
                raise

    def delete_request_log(self, log_id: int) -> bool:
        """Delete an existing gateway request log."""
        with self._get_session() as s:
            request_log = (
                s.query(GatewayRequestLog)
                .filter(GatewayRequestLog.id == log_id)
                .first()
            )
            if not request_log:
                return False

            try:
                s.delete(request_log)
                s.commit()
                return True
            except Exception:
                logger.exception(f"Failed to delete gateway request log {log_id}")
                s.rollback()
                raise

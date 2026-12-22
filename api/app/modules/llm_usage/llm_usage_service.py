import logging
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.core.prompt_identity import (
    compute_prompt_hash,
    system_prompt_from_prompt_text,
)
from app.modules.llm_usage.llm_usage_model import LlmUsageLog
from app.modules.llm_usage.llm_usage_schema import LlmUsageLogCreate, LlmUsageLogUpdate

logger = logging.getLogger(__name__)


class LlmUsageService:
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

    def get_llm_usage_logs(
        self,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> list[LlmUsageLog]:
        try:
            with self._get_read_session() as s:
                query = s.query(LlmUsageLog)

                if start_time:
                    query = query.filter(LlmUsageLog.created_at >= start_time)
                if end_time:
                    query = query.filter(LlmUsageLog.created_at <= end_time)

                return (
                    query.order_by(LlmUsageLog.created_at.desc())
                    .offset(skip)
                    .limit(limit)
                    .all()
                )
        except Exception:
            logger.exception("Failed to get LLM usage logs")
            raise

    def get_llm_usage_log(self, log_id: int) -> LlmUsageLog | None:
        with self._get_read_session() as s:
            return s.query(LlmUsageLog).filter(LlmUsageLog.id == log_id).first()

    def create_llm_usage_log(self, log_data: LlmUsageLogCreate) -> LlmUsageLog:
        llm_usage_log = LlmUsageLog(**log_data.model_dump(by_alias=False))
        with self._get_session() as s:
            try:
                s.add(llm_usage_log)
                s.commit()
                s.refresh(llm_usage_log)
                return llm_usage_log
            except Exception:
                logger.exception("Failed to create LLM usage log")
                s.rollback()
                raise

    def update_llm_usage_log(
        self, log_id: int, log_data: LlmUsageLogUpdate
    ) -> LlmUsageLog | None:
        with self._get_session() as s:
            llm_usage_log = (
                s.query(LlmUsageLog).filter(LlmUsageLog.id == log_id).first()
            )
            if not llm_usage_log:
                return None

            update_data = log_data.model_dump(exclude_unset=True)
            for key, value in update_data.items():
                setattr(llm_usage_log, key, value)

            try:
                s.commit()
                s.refresh(llm_usage_log)
                return llm_usage_log
            except Exception:
                logger.exception(f"Failed to update LLM usage log {log_id}")
                s.rollback()
                raise

    def delete_llm_usage_log(self, log_id: int) -> bool:
        with self._get_session() as s:
            llm_usage_log = (
                s.query(LlmUsageLog).filter(LlmUsageLog.id == log_id).first()
            )
            if not llm_usage_log:
                return False

            try:
                s.delete(llm_usage_log)
                s.commit()
                return True
            except Exception:
                logger.exception(f"Failed to delete LLM usage log {log_id}")
                s.rollback()
                raise

    def get_pending_cost_calculations(self, limit: int = 50) -> list[LlmUsageLog]:
        """Fetch pending requests for background cost calculation."""
        try:
            with self._get_read_session() as s:
                return (
                    s.query(LlmUsageLog)
                    .filter(LlmUsageLog.cost_calculated.is_(False))
                    .order_by(LlmUsageLog.id.asc())
                    .limit(limit)
                    .all()
                )
        except Exception:
            logger.exception("Failed to get pending cost calculations")
            raise

    def bulk_update_costs(self, updates: list[dict[str, Any]]) -> bool:
        """
        Bulk update cost and cost_calculated fields for LLM usage logs.
        `updates` should be a list of dicts, e.g.:
        [{"id": 1, "cost": Decimal("0.05"), "cost_calculated": True}, ...]
        """
        with self._get_session() as s:
            try:
                s.bulk_update_mappings(LlmUsageLog, updates)
                s.commit()
                return True
            except Exception:
                logger.exception("Failed to bulk update LLM usage logs")
                s.rollback()
                raise

    def backfill_prompt_hashes(self, batch_size: int = 500) -> tuple[int, int, int]:
        """Hash ``input_text`` of older rows that predate the ``prompt_hash`` column.

        ``input_text`` is the encoded prompt produced by
        ``LlmRouterService._prepare_prompts``; see
        :mod:`app.core.prompt_identity` for the encoding and its recovery rules.

        Rows whose encoding is ambiguous, or that have no system message, are
        skipped: a wrong attribution is worse than a missing one.

        Returns ``(scanned, updated, skipped)``.
        """
        scanned = updated = 0
        unparseable: set[int] = set()
        while True:
            with self._get_session() as s:
                query = s.query(LlmUsageLog).filter(
                    LlmUsageLog.prompt_hash.is_(None),
                    LlmUsageLog.input_text.isnot(None),
                )
                if unparseable:
                    query = query.filter(LlmUsageLog.id.notin_(unparseable))
                rows = query.order_by(LlmUsageLog.id.asc()).limit(batch_size).all()
                if not rows:
                    break

                scanned += len(rows)
                pending: list[dict[str, Any]] = []
                for row in rows:
                    system_prompt = system_prompt_from_prompt_text(row.input_text or "")
                    if system_prompt is None:
                        unparseable.add(row.id)
                        continue
                    pending.append(
                        {
                            "id": row.id,
                            "prompt_hash": compute_prompt_hash(system_prompt),
                        }
                    )
                if pending:
                    s.bulk_update_mappings(LlmUsageLog, pending)
                    s.commit()
                updated += len(pending)

            if len(rows) < batch_size:
                break
        return scanned, updated, scanned - updated

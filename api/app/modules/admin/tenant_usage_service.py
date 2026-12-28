"""Cross-tenant usage roll-up for the admin key console (Phase 8.5).

Admin-scoped, like ``AdminAuditLogService``: operators inspecting tenant keys
need a per-tenant view of spend, traffic, latency, and key health. Reads only;
no key material (plaintext or hash) is ever returned.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.database import SessionFactory, SessionLocal
from app.core.time_ranges import resolve_time_range
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.admin.admin_audit_log_service import UnauthenticatedAdminAccessError
from app.modules.admin.tenant_usage_schema import (
    TenantUsageSummaryItem,
    TenantUsageSummaryResponse,
)
from app.modules.api_keys.api_keys_model import ApiKey
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.llm_usage.llm_usage_model import LlmUsageLog


class TenantUsageSummaryService:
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

    def get_tenant_usage_summary(
        self,
        *,
        time_range: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        tenant_id: str | None = None,
        admin: AdminKeyIdentity | None = None,
    ) -> TenantUsageSummaryResponse:
        if admin is not None and not isinstance(admin, AdminKeyIdentity):
            raise UnauthenticatedAdminAccessError(
                "TenantUsageSummaryService requires a resolved AdminKeyIdentity "
                f"from AdminApiKeyGuard; got {type(admin).__name__}."
            )
        start_time, end_time, time_range_label = resolve_time_range(
            time_range=time_range, start_time=start_time, end_time=end_time
        )

        usage_filters = [
            LlmUsageLog.created_at >= start_time,
            LlmUsageLog.created_at <= end_time,
            LlmUsageLog.tenant_id.isnot(None),
        ]
        gateway_filters = [
            GatewayRequestLog.created_at >= start_time,
            GatewayRequestLog.created_at <= end_time,
            GatewayRequestLog.tenant_id.isnot(None),
        ]
        key_filters = [ApiKey.tenant_id.isnot(None)]
        if tenant_id:
            usage_filters.append(LlmUsageLog.tenant_id == tenant_id)
            gateway_filters.append(GatewayRequestLog.tenant_id == tenant_id)
            key_filters.append(ApiKey.tenant_id == tenant_id)

        stats: dict[str, dict[str, Any]] = {}

        def bucket(tid: str) -> dict[str, Any]:
            return stats.setdefault(
                tid,
                {
                    "usage_requests": 0,
                    "gateway_requests": 0,
                    "total_cost": 0.0,
                    "total_tokens": 0,
                    "latency_sum": 0.0,
                    "latency_count": 0,
                    "cache_hits": 0,
                    "active_keys": 0,
                    "total_keys": 0,
                    "last_request_at": None,
                },
            )

        def latest(
            current: datetime | None, candidate: datetime | None
        ) -> datetime | None:
            if candidate is None:
                return current
            if current is None:
                return candidate
            cur = current.replace(tzinfo=UTC) if current.tzinfo is None else current
            cand = (
                candidate.replace(tzinfo=UTC) if candidate.tzinfo is None else candidate
            )
            return current if cur >= cand else candidate

        with self._get_session() as session:
            usage_rows = session.execute(
                select(
                    LlmUsageLog.tenant_id,
                    func.count(LlmUsageLog.id).label("requests"),
                    func.sum(LlmUsageLog.cost).label("total_cost"),
                    func.sum(LlmUsageLog.total_tokens).label("total_tokens"),
                    func.max(LlmUsageLog.created_at).label("last_at"),
                )
                .where(*usage_filters)
                .group_by(LlmUsageLog.tenant_id)
            ).all()
            for row in usage_rows:
                if not row.tenant_id:
                    continue
                b = bucket(str(row.tenant_id))
                b["usage_requests"] = int(row.requests or 0)
                b["total_cost"] += float(row.total_cost or 0.0)
                b["total_tokens"] += int(row.total_tokens or 0)
                b["last_request_at"] = latest(b["last_request_at"], row.last_at)

            gateway_rows = session.execute(
                select(
                    GatewayRequestLog.tenant_id,
                    func.count(GatewayRequestLog.id).label("requests"),
                    func.avg(GatewayRequestLog.latency_ms).label("avg_latency"),
                    func.sum(
                        case(
                            (GatewayRequestLog.routing_decision != "LLM", 1),
                            else_=0,
                        )
                    ).label("cache_hits"),
                    func.max(GatewayRequestLog.created_at).label("last_at"),
                )
                .where(*gateway_filters)
                .group_by(GatewayRequestLog.tenant_id)
            ).all()
            for row in gateway_rows:
                if not row.tenant_id:
                    continue
                b = bucket(str(row.tenant_id))
                b["gateway_requests"] = int(row.requests or 0)
                b["latency_sum"] = float(row.avg_latency or 0.0) * int(
                    row.requests or 0
                )
                b["latency_count"] = int(row.requests or 0)
                b["cache_hits"] = int(row.cache_hits or 0)
                b["last_request_at"] = latest(b["last_request_at"], row.last_at)

            key_rows = session.execute(
                select(
                    ApiKey.tenant_id,
                    func.count(ApiKey.id).label("total_keys"),
                    func.sum(case((ApiKey.is_active.is_(True), 1), else_=0)).label(
                        "active_keys"
                    ),
                )
                .where(*key_filters)
                .group_by(ApiKey.tenant_id)
            ).all()
            for row in key_rows:
                if not row.tenant_id:
                    continue
                b = bucket(str(row.tenant_id))
                b["total_keys"] = int(row.total_keys or 0)
                b["active_keys"] = int(row.active_keys or 0)

        items: list[TenantUsageSummaryItem] = []
        for tid, b in stats.items():
            requests = max(b["usage_requests"], b["gateway_requests"])
            avg_latency = (
                round(b["latency_sum"] / b["latency_count"], 2)
                if b["latency_count"] > 0
                else 0.0
            )
            cache_rate = (
                round(b["cache_hits"] / b["gateway_requests"] * 100.0, 2)
                if b["gateway_requests"] > 0
                else 0.0
            )
            items.append(
                TenantUsageSummaryItem(
                    tenant_id=tid,
                    requests=requests,
                    total_cost=round(b["total_cost"], 6),
                    total_tokens=b["total_tokens"],
                    avg_latency_ms=avg_latency,
                    cache_hits=b["cache_hits"],
                    cache_hit_rate=cache_rate,
                    active_keys=b["active_keys"],
                    total_keys=b["total_keys"],
                    last_request_at=b["last_request_at"],
                )
            )
        items.sort(
            key=lambda item: (
                -item.total_cost,
                -item.requests,
                -item.total_keys,
                item.tenant_id,
            )
        )
        return TenantUsageSummaryResponse(time_range=time_range_label, tenants=items)

    # Convenience alias for callers that name the read like the analytics API.
    def list_tenant_usage(
        self,
        *,
        time_range: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        tenant_id: str | None = None,
    ) -> TenantUsageSummaryResponse:
        return self.get_tenant_usage_summary(
            time_range=time_range,
            start_time=start_time,
            end_time=end_time,
            tenant_id=tenant_id,
        )


tenant_usage_summary_service = TenantUsageSummaryService()


def get_tenant_usage_summary_service() -> TenantUsageSummaryService:
    return tenant_usage_summary_service

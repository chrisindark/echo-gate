"""Admin per-tenant usage summary tests (Phase 8.5)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.main import app
from app.modules.admin.admin_api_keys_service import (
    AdminKeyIdentity,
    admin_api_key_service,
)
from app.modules.admin.tenant_usage_service import (
    TenantUsageSummaryService,
    get_tenant_usage_summary_service,
)
from app.modules.api_keys.api_keys_model import ApiKey
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.llm_usage.llm_usage_model import LlmUsageLog

START = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
END = datetime(2026, 1, 1, 11, 0, tzinfo=UTC)


@pytest.fixture
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def service(engine):
    return TenantUsageSummaryService(session_factory=sessionmaker(bind=engine))


def _seed(session_factory):
    session = session_factory()
    try:
        session.add_all(
            [
                ApiKey(
                    name="acme-prod",
                    key_prefix="eg_acme1234",
                    key_hash="hash-acme-1",
                    tenant_id="acme",
                    is_active=True,
                ),
                ApiKey(
                    name="acme-old",
                    key_prefix="eg_acme5678",
                    key_hash="hash-acme-2",
                    tenant_id="acme",
                    is_active=False,
                ),
                ApiKey(
                    name="beta-prod",
                    key_prefix="eg_beta1234",
                    key_hash="hash-beta-1",
                    tenant_id="beta",
                    is_active=True,
                ),
                ApiKey(
                    name="gamma-idle",
                    key_prefix="eg_gamma123",
                    key_hash="hash-gamma-1",
                    tenant_id="gamma",
                    is_active=True,
                ),
            ]
        )
        session.add_all(
            [
                GatewayRequestLog(
                    query_text="acme live",
                    routing_decision="LLM",
                    tenant_id="acme",
                    latency_ms=100,
                    created_at=START + timedelta(minutes=1),
                ),
                GatewayRequestLog(
                    query_text="acme cache",
                    routing_decision="REDIS_EXACT",
                    tenant_id="acme",
                    latency_ms=20,
                    created_at=START + timedelta(minutes=2),
                ),
                GatewayRequestLog(
                    query_text="beta live",
                    routing_decision="LLM",
                    tenant_id="beta",
                    latency_ms=40,
                    created_at=START + timedelta(minutes=3),
                ),
                GatewayRequestLog(
                    query_text="old acme",
                    routing_decision="LLM",
                    tenant_id="acme",
                    latency_ms=999,
                    created_at=START - timedelta(days=30),
                ),
            ]
        )
        session.add_all(
            [
                LlmUsageLog(
                    service_name="openai",
                    model="gpt-4o-mini",
                    caller_service_name="tests",
                    tenant_id="acme",
                    total_tokens=100,
                    cost=0.5,
                    created_at=START + timedelta(minutes=1),
                ),
                LlmUsageLog(
                    service_name="openai",
                    model="gpt-4o-mini",
                    caller_service_name="tests",
                    tenant_id="acme",
                    total_tokens=50,
                    cost=0.25,
                    created_at=START + timedelta(minutes=2),
                ),
                LlmUsageLog(
                    service_name="gemini",
                    model="gemini-2.0-flash",
                    caller_service_name="tests",
                    tenant_id="beta",
                    total_tokens=10,
                    cost=1.0,
                    created_at=START + timedelta(minutes=3),
                ),
                LlmUsageLog(
                    service_name="openai",
                    model="gpt-4o-mini",
                    caller_service_name="tests",
                    tenant_id="acme",
                    total_tokens=999,
                    cost=9.0,
                    created_at=START - timedelta(days=30),
                ),
            ]
        )
        session.commit()
    finally:
        session.close()


def test_summary_rolls_up_spend_latency_and_key_counts(service, engine):
    _seed(sessionmaker(bind=engine))
    data = service.get_tenant_usage_summary(start_time=START, end_time=END)

    assert data.time_range is None
    assert [item.tenant_id for item in data.tenants] == ["beta", "acme", "gamma"]

    by_tenant = {item.tenant_id: item for item in data.tenants}
    acme = by_tenant["acme"]
    assert acme.requests == 2
    assert acme.total_cost == pytest.approx(0.75)
    assert acme.total_tokens == 150
    assert acme.avg_latency_ms == pytest.approx(60.0)
    assert acme.cache_hits == 1
    assert acme.cache_hit_rate == pytest.approx(50.0)
    assert acme.active_keys == 1
    assert acme.total_keys == 2
    assert acme.last_request_at is not None

    beta = by_tenant["beta"]
    assert beta.requests == 1
    assert beta.total_cost == pytest.approx(1.0)
    assert beta.avg_latency_ms == pytest.approx(40.0)
    assert beta.cache_hit_rate == 0.0

    # A keyed tenant with no traffic still appears, with zero usage.
    gamma = by_tenant["gamma"]
    assert gamma.requests == 0
    assert gamma.total_cost == 0.0
    assert gamma.active_keys == 1
    assert gamma.total_keys == 1
    assert gamma.last_request_at is None


def test_summary_respects_time_range_and_tenant_filter(service, engine):
    _seed(sessionmaker(bind=engine))
    data = service.get_tenant_usage_summary(
        start_time=START, end_time=END, tenant_id="acme"
    )
    assert [item.tenant_id for item in data.tenants] == ["acme"]
    assert data.tenants[0].total_cost == pytest.approx(0.75)
    assert data.tenants[0].total_tokens == 150

    # The 30-day-old acme rows are included only when the window reaches them.
    wide = service.get_tenant_usage_summary(
        start_time=START - timedelta(days=31),
        end_time=END,
        tenant_id="acme",
    )
    assert wide.tenants[0].total_cost == pytest.approx(9.75)
    assert wide.tenants[0].requests == 3


def test_summary_time_range_label_and_alias(service, engine):
    _seed(sessionmaker(bind=engine))
    data = service.list_tenant_usage(time_range="7d")
    assert data.time_range == "7d"
    assert {item.tenant_id for item in data.tenants} >= {"acme", "beta", "gamma"}


def test_summary_requires_admin_identity_when_supplied(service):
    from app.modules.admin.admin_audit_log_service import (
        UnauthenticatedAdminAccessError,
    )

    with pytest.raises(UnauthenticatedAdminAccessError):
        service.get_tenant_usage_summary(admin="not-admin")  # type: ignore[arg-type]


def test_tenant_usage_http_scope_and_shape(engine, monkeypatch):
    _seed(sessionmaker(bind=engine))
    identities = {
        "ega-keys": AdminKeyIdentity(
            key_id=1, name="keys-reader", scopes=frozenset({"keys:read"})
        ),
        "ega-quota": AdminKeyIdentity(
            key_id=2, name="quota", scopes=frozenset({"quota:read"})
        ),
    }
    monkeypatch.setattr(
        admin_api_key_service,
        "resolve_admin_key",
        lambda key: identities.get(key),
    )
    service = TenantUsageSummaryService(session_factory=sessionmaker(bind=engine))
    saved = dict(app.dependency_overrides)
    app.dependency_overrides[get_tenant_usage_summary_service] = lambda: service
    try:
        client = TestClient(app, raise_server_exceptions=False)
        assert client.get("/api/v1/admin/tenants/usage").status_code == 401
        assert (
            client.get(
                "/api/v1/admin/tenants/usage",
                headers={"X-Admin-Key": "ega-quota"},
            ).status_code
            == 403
        )
        resp = client.get(
            "/api/v1/admin/tenants/usage",
            params={
                "tenant_id": "acme",
                "start_time": START.isoformat(),
                "end_time": END.isoformat(),
            },
            headers={"X-Admin-Key": "ega-keys"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()["response"]
        assert body["tenants"][0]["tenant_id"] == "acme"
        assert body["tenants"][0]["total_cost"] == pytest.approx(0.75)
        assert body["tenants"][0]["active_keys"] == 1
        assert body["tenants"][0]["total_keys"] == 2
        # Key material is never part of the summary payload.
        assert "hash-acme" not in resp.text
        assert "eg_acme" not in resp.text
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)

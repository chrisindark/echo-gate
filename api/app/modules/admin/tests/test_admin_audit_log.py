"""Admin audit trail tests.

Layers:
1. Service tests on SQLite (record/list/filters/guard rails).
2. Middleware unit tests driving the pure-ASGI middleware with a fake inner
   app — no live Postgres or routing needed.
3. HTTP tests (TestClient + SQLite) for the read endpoint behind the real
   ``AdminApiKeyGuard`` (key resolution monkeypatched), plus one full-stack
   probe route proving guard → middleware → exactly one row.
4. A Postgres integration test (skips when unreachable or unmigrated) that
   verifies the append-only privilege grant.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import config
from app.core.guards import require_admin_scope
from app.main import app
from app.modules.admin.admin_api_keys_service import (
    AdminKeyIdentity,
    admin_api_key_service,
)
from app.modules.admin.admin_audit_log_model import AdminAuditLog
from app.modules.admin.admin_audit_log_service import (
    AdminAuditLogService,
    UnauthenticatedAdminAccessError,
    admin_audit_log_service,
    get_admin_audit_log_service,
)
from app.modules.admin.admin_audit_middleware import (
    AdminAuditMiddleware,
    actor_admin_key_id,
    should_audit,
)


def _admin(key_id: int = 1, scopes: frozenset[str] = frozenset({"audit:read"})):
    return AdminKeyIdentity(key_id=key_id, name="test-admin", scopes=scopes)


@pytest.fixture
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    AdminAuditLog.__table__.create(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def service(engine):
    return AdminAuditLogService(session_factory=sessionmaker(bind=engine))


def _seed(service, **overrides):
    row = AdminAuditLog(
        actor_admin_key_id=overrides.get("actor_admin_key_id", 1),
        action=overrides.get("action", "POST /api/v1/admin/llm-quota/"),
        target=overrides.get("target", "/api/v1/admin/llm-quota/"),
        request_id=overrides.get("request_id", "req-1"),
    )
    if "created_at" in overrides:
        row.created_at = overrides["created_at"]
    with service._get_session() as session:
        session.add(row)
        session.commit()
    return row


# --- 1. service layer -------------------------------------------------------


def test_record_persists_row(service):
    row = service.record(
        actor_admin_key_id=7,
        action="DELETE /api/v1/admin/cache/entry/{point_id}",
        target="/api/v1/admin/cache/entry/abc",
        request_id="corr-1",
    )
    assert row.id is not None
    assert row.actor_admin_key_id == 7
    assert row.created_at is not None


def test_list_filters_and_pagination(service):
    now = datetime.now(UTC)
    _seed(
        service,
        actor_admin_key_id=1,
        request_id="r-old",
        created_at=now - timedelta(days=2),
    )
    _seed(
        service,
        actor_admin_key_id=1,
        request_id="r-mid",
        created_at=now - timedelta(days=1),
    )
    _seed(
        service,
        actor_admin_key_id=2,
        action="POST /api/v1/admin/cache/warmup",
        target="/api/v1/admin/cache/warmup",
        request_id="r-new",
        created_at=now,
    )

    rows, total = service.list_logs(_admin())
    assert total == 3
    assert [r.request_id for r in rows] == ["r-new", "r-mid", "r-old"]  # newest first

    rows, total = service.list_logs(_admin(), actor_admin_key_id=2)
    assert total == 1 and rows[0].request_id == "r-new"

    rows, _ = service.list_logs(_admin(), action="POST /api/v1/admin/cache/warmup")
    assert total == 1 and len(rows) == 1

    rows, _ = service.list_logs(_admin(), target_contains="llm-quota")
    assert {r.request_id for r in rows} == {"r-old", "r-mid"}

    rows, _ = service.list_logs(_admin(), request_id="r-mid")
    assert len(rows) == 1

    rows, total = service.list_logs(_admin(), created_from=now - timedelta(hours=12))
    assert total == 1 and rows[0].request_id == "r-new"

    rows, total = service.list_logs(_admin(), skip=2, limit=1)
    assert total == 3 and len(rows) == 1 and rows[0].request_id == "r-old"


def test_list_requires_admin_identity(service):
    with pytest.raises(UnauthenticatedAdminAccessError):
        service.list_logs("not-an-identity")  # type: ignore[arg-type]


def test_append_only_shape(service):
    columns = {c.name for c in AdminAuditLog.__table__.columns}
    assert columns == {
        "id",
        "actor_admin_key_id",
        "action",
        "target",
        "request_id",
        "created_at",
    }
    assert not hasattr(service, "update")
    assert not hasattr(service, "delete")


# --- 2. middleware unit layer ----------------------------------------------


@pytest.mark.parametrize(
    "method,status,actor,expected",
    [
        ("POST", 201, 1, True),
        ("DELETE", 200, 1, True),
        ("PUT", 204, 1, True),
        ("GET", 200, 1, False),
        ("HEAD", 200, 1, False),
        ("POST", 403, 1, False),  # rejected attempt mutated nothing
        ("POST", 422, 1, False),
        ("POST", 500, 1, False),
        ("POST", 200, None, False),  # no admin guard ran
        ("POST", None, 1, False),  # no response observed
    ],
)
def test_should_audit_matrix(method, status, actor, expected):
    assert should_audit(method, status, actor) is expected


def test_actor_extraction_prefers_scope_then_state():
    assert actor_admin_key_id({"admin_key_id": 3}) == 3
    assert actor_admin_key_id({"state": {"admin_key_id": 4}}) == 4
    assert actor_admin_key_id({}) is None
    assert actor_admin_key_id({"admin_key_id": "not-an-int"}) is None


async def _drive_middleware(service_factory, *, method="POST", status=201, actor=9):
    sent: list[dict] = []

    async def inner_app(scope, receive, send):
        scope["admin_key_id"] = actor
        scope["route"] = SimpleNamespace(path="/api/v1/admin/probe/{item_id}")
        scope["correlation_id"] = "corr-42"
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive():
        return {"type": "http.request", "body": b"{}"}

    async def send(message):
        sent.append(message)

    service = AdminAuditLogService(session_factory=service_factory)
    original = admin_audit_log_service._session_factory
    admin_audit_log_service._session_factory = service_factory
    try:
        middleware = AdminAuditMiddleware(inner_app)
        scope = {
            "type": "http",
            "method": method,
            "path": "/api/v1/admin/probe/123",
            "headers": [],
        }
        await middleware(scope, receive, send)
    finally:
        admin_audit_log_service._session_factory = original
    return service, sent


@pytest.mark.asyncio
async def test_middleware_writes_exactly_one_row(engine):
    factory = sessionmaker(bind=engine)
    service, sent = await _drive_middleware(factory)
    assert sent[0]["status"] == 201
    rows, total = service.list_logs(_admin())
    assert total == 1
    assert rows[0].actor_admin_key_id == 9
    assert rows[0].action == "POST /api/v1/admin/probe/{item_id}"
    assert rows[0].target == "/api/v1/admin/probe/123"
    assert rows[0].request_id == "corr-42"


@pytest.mark.asyncio
async def test_middleware_skips_safe_methods_and_errors(engine):
    factory = sessionmaker(bind=engine)
    service = AdminAuditLogService(session_factory=factory)
    await _drive_middleware(factory, method="GET", status=200)
    await _drive_middleware(factory, method="POST", status=422)
    _, total = service.list_logs(_admin())
    assert total == 0


@pytest.mark.asyncio
async def test_middleware_fail_open_when_audit_write_explodes(engine, monkeypatch):
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(
        admin_audit_log_service,
        "record",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    _, sent = await _drive_middleware(factory)
    assert sent[0]["status"] == 201  # response unaffected


# --- 3. HTTP layer ----------------------------------------------------------


class _ProbeBody(BaseModel):
    note: str


@pytest.fixture
def http_client(engine, monkeypatch):
    factory = sessionmaker(bind=engine)
    service = AdminAuditLogService(session_factory=factory)
    monkeypatch.setattr(admin_audit_log_service, "_session_factory", factory)

    identities = {
        "ega-audit": _admin(11, frozenset({"audit:read"})),
        "ega-quota": _admin(12, frozenset({"quota:read"})),
        "ega-cache": _admin(13, frozenset({"cache:write"})),
    }
    monkeypatch.setattr(
        admin_api_key_service,
        "resolve_admin_key",
        lambda key: identities.get(key),
    )

    @app.post(
        "/api/v1/admin/audit-probe",
        dependencies=[Depends(require_admin_scope("cache:write"))],
    )
    async def _probe(payload: _ProbeBody):
        return {"ok": True}

    saved_overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_admin_audit_log_service] = lambda: service
    try:
        yield TestClient(app, raise_server_exceptions=False), service
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved_overrides)
        app.router.routes[:] = [
            r
            for r in app.router.routes
            if getattr(r, "path", None) != "/api/v1/admin/audit-probe"
        ]
        app.openapi_schema = None


def test_probe_route_writes_exactly_one_row_without_secrets(http_client):
    client, service = http_client
    resp = client.post(
        "/api/v1/admin/audit-probe",
        json={"note": "sk-live-secret-value"},
        headers={"X-Admin-Key": "ega-cache", "X-Correlation-ID": "corr-probe"},
    )
    assert resp.status_code == 200
    rows, total = service.list_logs(_admin())
    assert total == 1
    row = rows[0]
    assert row.actor_admin_key_id == 13
    assert row.action == "POST /api/v1/admin/audit-probe"
    assert row.target == "/api/v1/admin/audit-probe"
    assert row.request_id == "corr-probe"
    persisted = " ".join([row.action, row.target, row.request_id or ""])
    assert "sk-live-secret-value" not in persisted
    assert "ega-cache" not in persisted


def test_probe_fail_open_when_audit_write_raises(http_client, monkeypatch):
    client, _service = http_client
    monkeypatch.setattr(
        admin_audit_log_service,
        "record",
        lambda **kw: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    resp = client.post(
        "/api/v1/admin/audit-probe",
        json={"note": "x"},
        headers={"X-Admin-Key": "ega-cache"},
    )
    assert resp.status_code == 200


def test_read_endpoint_filters_and_scope_enforcement(http_client):
    client, service = http_client
    _seed(service, actor_admin_key_id=11, request_id="seed-1")
    _seed(service, actor_admin_key_id=99, request_id="seed-2")

    missing = client.get("/api/v1/admin/audit-log/")
    assert missing.status_code == 401

    forbidden = client.get(
        "/api/v1/admin/audit-log/", headers={"X-Admin-Key": "ega-quota"}
    )
    assert forbidden.status_code == 403

    ok = client.get(
        "/api/v1/admin/audit-log/?actor_admin_key_id=11",
        headers={"X-Admin-Key": "ega-audit"},
    )
    assert ok.status_code == 200
    body = ok.json()["response"]
    assert body["total"] == 1
    assert body["logs"][0]["request_id"] == "seed-1"
    assert body["logs"][0]["actor_admin_key_id"] == 11


# --- 4. Postgres integration (skip when unreachable/unmigrated) ------------


def _postgres_ready_with_table() -> bool:
    try:
        eng = create_engine(config.DATABASE_URL, connect_args={"connect_timeout": 3})
        with eng.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_name = 'admin_audit_log'"
                )
            ).scalar()
        eng.dispose()
        return found == 1
    except Exception:
        return False


@pytest.mark.skipif(
    not _postgres_ready_with_table(),
    reason="Postgres unreachable or admin_audit_log migration not applied",
)
def test_postgres_append_only_privileges():
    from app.core.database import SessionLocal

    service = AdminAuditLogService(session_factory=SessionLocal)
    with SessionLocal() as session:
        session.add(
            AdminAuditLog(
                actor_admin_key_id=1,
                action="POST /api/v1/admin/probe",
                target="/api/v1/admin/probe",
                request_id="itest-audit-sentinel",
            )
        )
        session.flush()
        row = session.scalar(
            text(
                "SELECT request_id FROM admin_audit_log WHERE request_id = 'itest-audit-sentinel'"
            )
        )
        assert row == "itest-audit-sentinel"
        with pytest.raises(Exception, match="permission denied|PermissionDenied"):
            session.execute(
                text(
                    "UPDATE admin_audit_log SET action = 'x' WHERE request_id = 'itest-audit-sentinel'"
                )
            )
        session.rollback()
    assert service is not None

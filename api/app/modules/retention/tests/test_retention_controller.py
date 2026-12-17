from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import get_llm_router_service, get_redis_service
from app.modules.admin.admin_api_keys_service import (
    AdminKeyIdentity,
    admin_api_key_service,
)
from app.modules.admin.admin_audit_middleware import AdminAuditMiddleware
from app.modules.retention.retention_controller import api_v1_router
from app.modules.retention.retention_schema import (
    TenantDataExportResponse,
    TenantEraseTableResult,
)


def _app(monkeypatch):
    app = FastAPI()
    app.add_middleware(AdminAuditMiddleware)
    app.include_router(api_v1_router)

    def _resolve(raw):
        if raw == "ret-read":
            return AdminKeyIdentity(
                key_id=1, name="r", scopes=frozenset({"retention:read"})
            )
        if raw == "ret-write":
            return AdminKeyIdentity(
                key_id=2, name="w", scopes=frozenset({"retention:write"})
            )
        if raw == "no-scope":
            return AdminKeyIdentity(
                key_id=3, name="n", scopes=frozenset({"cache:read"})
            )
        return None

    monkeypatch.setattr(admin_api_key_service, "resolve_admin_key", _resolve)
    redis = MagicMock()
    redis.delete = AsyncMock()
    app.dependency_overrides[get_redis_service] = lambda: redis
    router = SimpleNamespace(llm_cache_service=MagicMock())
    app.dependency_overrides[get_llm_router_service] = lambda: router
    return app, router


def test_export_requires_scope(monkeypatch):
    app, _ = _app(monkeypatch)
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/admin/tenants/t1/export",
            headers={"X-Admin-Key": "no-scope"},
            json={},
        )
    assert r.status_code == 403


def test_erase_requires_confirm_for_real(monkeypatch):
    app, _ = _app(monkeypatch)
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/admin/tenants/t1/erase",
            headers={"X-Admin-Key": "ret-write"},
            json={"dry_run": False, "confirm": False},
        )
    assert r.status_code == 400


def test_export_returns_scoped_payload(monkeypatch):
    from app.modules.retention import retention_controller

    app, _ = _app(monkeypatch)
    monkeypatch.setattr(
        retention_controller.RetentionService,
        "export_tenant_data",
        lambda self, tenant_id, limit_per_table=10000: TenantDataExportResponse(
            tenant_id=tenant_id,
            tables={"gateway_requests": []},
            counts={"gateway_requests": 0},
            truncated={"gateway_requests": False},
        ),
    )
    with TestClient(app) as client:
        r = client.post(
            "/api/v1/admin/tenants/t1/export",
            headers={"X-Admin-Key": "ret-read"},
            json={},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["response"]["tenant_id"] == "t1"


def test_erase_dry_run_calls_services(monkeypatch):
    from app.modules.retention import retention_controller

    app, router = _app(monkeypatch)
    router.llm_cache_service.purge_tenant.return_value = {
        "matched": 2,
        "deleted": 0,
        "point_ids": [],
        "exact_hashes": ["h1"],
    }

    monkeypatch.setattr(
        retention_controller.RetentionService,
        "erase_tenant_db",
        lambda self, tenant_id, dry_run: [
            TenantEraseTableResult(name="gateway_requests", matched=3, deleted=0)
        ],
    )

    with TestClient(app) as client:
        r = client.post(
            "/api/v1/admin/tenants/t1/erase",
            headers={"X-Admin-Key": "ret-write"},
            json={"dry_run": True, "confirm": False},
        )
    assert r.status_code == 200
    resp = r.json()["response"]
    assert resp["dry_run"] is True
    assert resp["qdrant_matched"] == 2
    assert resp["db"][0]["name"] == "gateway_requests"

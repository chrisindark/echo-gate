"""Correlation middleware must wrap identity resolution, not sit inside it.

Starlette runs the last middleware added as the outermost one. Registering the
correlation middleware first (the old order) left key resolution outside the
correlation context and outside the access log, and under-reported latency.
"""

import logging
import time
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.middleware.cors import CORSMiddleware

from app.core.idempotency import IdempotencyMiddleware
from app.core.identity import Identity
from app.core.logger import get_correlation_id
from app.core.middlewares import (
    CorrelationIdMiddleware,
    RequestBodyLimitMiddleware,
    RequestRateLimitMiddleware,
    SecurityHeadersMiddleware,
    TenantContextMiddleware,
    UserMiddleware,
)
from app.main import app
from app.modules.admin.admin_audit_middleware import AdminAuditMiddleware


def test_correlation_middleware_is_registered_outermost():
    # Starlette stores the outermost middleware first in user_middleware.
    # AdminAuditMiddleware sits directly inside correlation (it reads the
    # correlation id the outer middleware stamps on the scope) and outside
    # CORS/tenant/user, as before. IdempotencyMiddleware runs right after
    # TenantContextMiddleware (owner identity resolved) and before UserMiddleware
    # and the route dependencies.
    assert [middleware.cls for middleware in app.user_middleware] == [
        CorrelationIdMiddleware,
        AdminAuditMiddleware,
        SecurityHeadersMiddleware,
        CORSMiddleware,
        RequestRateLimitMiddleware,
        RequestBodyLimitMiddleware,
        TenantContextMiddleware,
        IdempotencyMiddleware,
        UserMiddleware,
    ]


def test_identity_resolution_runs_inside_the_correlation_context():
    captured: dict[str, str] = {}

    class Provider:
        def resolve(self, headers):
            captured["cid"] = get_correlation_id()
            return Identity(tenant_id="tenant-a", user_id="user-a")

    with patch("app.core.identity.default_provider", return_value=Provider()):
        response = TestClient(app).get(
            "/", headers={"X-API-Key": "key", "X-Correlation-ID": "cid-123"}
        )

    assert response.status_code == 200
    assert captured["cid"] == "cid-123"


def test_access_log_includes_identity_resolution_latency(caplog):
    class SlowProvider:
        def resolve(self, headers):
            time.sleep(0.06)
            return Identity(tenant_id="tenant-a", user_id="user-a")

    with (
        patch("app.core.identity.default_provider", return_value=SlowProvider()),
        caplog.at_level(logging.INFO, logger="app.core.middlewares"),
    ):
        response = TestClient(app).get("/", headers={"X-API-Key": "key"})

    assert response.status_code == 200
    entries = [
        record
        for record in caplog.records
        if record.name == "app.core.middlewares" and "GET /" in record.message
    ]
    assert entries
    assert entries[-1].duration_ms >= 50


def test_identity_resolution_failure_is_still_logged(caplog):
    with (
        patch(
            "app.core.identity.default_provider",
            side_effect=RuntimeError("identity offline"),
        ),
        caplog.at_level(logging.INFO, logger="app.core.middlewares"),
    ):
        response = TestClient(app, raise_server_exceptions=False).get(
            "/", headers={"X-API-Key": "key"}
        )

    assert response.status_code == 500
    assert any(
        record.name == "app.core.middlewares"
        and '"GET /' in record.message
        and " 500 " in record.message
        for record in caplog.records
    )

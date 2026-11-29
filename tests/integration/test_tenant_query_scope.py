"""A tenant filter must never override the tenant resolved from the API key."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.dependencies import get_gateway_requests_service
from app.main import app
from app.modules.api_keys.api_keys_service import ApiKeyIdentity, api_key_service

IDENTITY = ApiKeyIdentity(api_key_id=1, tenant_id="tenant-a", user_id="user-a")
HEADERS = {"X-API-Key": "tenant-key"}
READ_PATHS = (
    "/api/v1/analytics/dashboard",
    "/api/v1/analytics/latency",
    "/api/v1/gateway-requests/",
)


@pytest.fixture
def client():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


def _services():
    """Return the identity patch, analytics-service patch, and a gateway fake."""
    return (
        patch.object(api_key_service, "resolve_api_key", return_value=IDENTITY),
        patch("app.modules.analytics.analytics_controller.AnalyticsService"),
        MagicMock(),
    )


def _use_gateway_fake(fake):
    app.dependency_overrides[get_gateway_requests_service] = lambda: fake


@pytest.mark.parametrize("path", READ_PATHS)
def test_foreign_tenant_filter_is_rejected(client, path):
    identity_patch, analytics_patch, gateway = _services()
    _use_gateway_fake(gateway)
    with identity_patch, analytics_patch as analytics_cls:
        response = client.get(path, params={"tenant_id": "tenant-b"}, headers=HEADERS)
    assert response.status_code == 403
    assert response.json()["detail"]["error_code"] == "tenant_scope_violation"
    analytics_cls.return_value.get_dashboard_data.assert_not_called()
    analytics_cls.return_value.get_latency_metrics.assert_not_called()
    gateway.get_request_logs.assert_not_called()


@pytest.mark.parametrize("path", READ_PATHS)
def test_matching_tenant_filter_is_applied(client, path):
    identity_patch, analytics_patch, gateway = _services()
    _use_gateway_fake(gateway)
    with identity_patch, analytics_patch as analytics_cls:
        analytics_cls.return_value.get_dashboard_data.return_value = None
        analytics_cls.return_value.get_latency_metrics.return_value = None
        gateway.get_request_logs.return_value = ([], 0)
        response = client.get(path, params={"tenant_id": "tenant-a"}, headers=HEADERS)
    assert response.status_code == 200
    for called in (
        analytics_cls.return_value.get_dashboard_data,
        analytics_cls.return_value.get_latency_metrics,
        gateway.get_request_logs,
    ):
        if called.call_args is not None:
            assert called.call_args.kwargs["tenant_id"] == "tenant-a"


def test_missing_tenant_filter_keeps_the_resolved_tenant(client):
    identity_patch, analytics_patch, _gateway = _services()
    with identity_patch, analytics_patch as analytics_cls:
        analytics_cls.return_value.get_dashboard_data.return_value = None
        response = client.get("/api/v1/analytics/dashboard", headers=HEADERS)
    assert response.status_code == 200
    assert (
        analytics_cls.return_value.get_dashboard_data.call_args.kwargs["tenant_id"]
        is None
    )

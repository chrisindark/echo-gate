"""Auth gate for operational routes that used to be publicly writable.

Trace ingestion, usage writes, evaluation control, and the verifier endpoint are
operator surfaces. A tenant key must not authorize them; an admin key needs the
matching scope. Tenant-facing reads keep using the normal API key.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.dependencies import get_gateway_requests_service
from app.main import app
from app.modules.admin.admin_api_keys_service import (
    AdminKeyIdentity,
    admin_api_key_service,
)
from app.modules.gateway_requests.gateway_requests_schema import (
    GatewayRequestLogResponse,
    RoutingDecision,
)

ADMIN_ROUTES = (
    (
        "post",
        "/api/v1/gateway-requests/",
        {"query_text": "q", "routing_decision": "LLM"},
    ),
    ("get", "/api/v1/gateway-requests/pending-evaluations", None),
    ("put", "/api/v1/gateway-requests/1", {"evaluation_status": "EVALUATED"}),
    ("delete", "/api/v1/gateway-requests/1", None),
    ("post", "/api/v1/gateway-requests/evaluate", None),
    (
        "post",
        "/api/v1/llm-usage/",
        {
            "service_name": "openai",
            "model": "gpt-4o",
            "caller_service_name": "test",
        },
    ),
    ("put", "/api/v1/llm-usage/1", {"prompt_tokens": 1}),
    ("delete", "/api/v1/llm-usage/1", None),
    ("post", "/api/v1/llm-usage/calculate-costs", None),
    ("post", "/api/v1/verifier/predict/rerank", {"query": "q", "candidates": ["c"]}),
)
TENANT_READ_ROUTES = (
    ("get", "/api/v1/llm-usage/", None),
    ("get", "/api/v1/llm-usage/1", None),
)
PROTECTED_ROUTES = ADMIN_ROUTES + TENANT_READ_ROUTES


@pytest.fixture
def client():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


def _request(client, method, path, body, headers=None):
    return client.request(method, path, json=body, headers=headers or {})


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED_ROUTES)
def test_operational_routes_reject_unauthenticated_callers(client, method, path, body):
    assert _request(client, method, path, body).status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_admin_routes_reject_a_key_without_the_required_scope(
    client, method, path, body
):
    identity = AdminKeyIdentity(
        key_id=1, name="reader", scopes=frozenset({"quota:read"})
    )
    with patch.object(
        admin_api_key_service, "resolve_admin_key", return_value=identity
    ):
        response = _request(
            client, method, path, body, headers={"X-Admin-Key": "wrong-scope"}
        )
    assert response.status_code == 403


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ROUTES)
def test_tenant_key_never_authorizes_admin_routes(client, method, path, body):
    response = _request(client, method, path, body, headers={"X-API-Key": "tenant-key"})
    assert response.status_code == 401


def test_scoped_admin_key_authorizes_trace_ingestion(client):
    identity = AdminKeyIdentity(
        key_id=2, name="writer", scopes=frozenset({"gateway:write"})
    )
    now = datetime.now(UTC)
    stored = GatewayRequestLogResponse(
        id=1,
        query_text="q",
        routing_decision=RoutingDecision.LLM,
        created_at=now,
        updated_at=now,
        evaluation_status="PENDING",
    )
    fake_service = MagicMock()
    fake_service.log_request.return_value = stored
    app.dependency_overrides[get_gateway_requests_service] = lambda: fake_service

    with patch.object(
        admin_api_key_service, "resolve_admin_key", return_value=identity
    ):
        response = _request(
            client,
            "post",
            "/api/v1/gateway-requests/",
            {"query_text": "q", "routing_decision": "LLM"},
            headers={"X-Admin-Key": "scoped"},
        )
    assert response.status_code == 201
    assert response.json()["response"]["id"] == 1

"""The middleware's identity result is reused by the route guard."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.modules.api_keys.api_keys_service import ApiKeyIdentity, api_key_service

IDENTITY = ApiKeyIdentity(api_key_id=7, tenant_id="tenant-a", user_id="user-a")


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_keyed_request_resolves_credential_once(client):
    with patch.object(
        api_key_service, "resolve_api_key", return_value=IDENTITY
    ) as resolve:
        response = client.get("/api/v1/models", headers={"X-API-Key": "eg_test_key"})

    assert response.status_code == 200
    assert resolve.call_count == 1


def test_bearer_request_resolves_credential_once(client):
    with patch.object(
        api_key_service, "resolve_api_key", return_value=IDENTITY
    ) as resolve:
        response = client.get(
            "/api/v1/models", headers={"Authorization": "Bearer eg_test_key"}
        )

    assert response.status_code == 200
    assert resolve.call_count == 1


def test_unknown_key_is_rejected_without_anonymous_fallback(client):
    with patch.object(api_key_service, "resolve_api_key", return_value=None):
        response = client.get("/api/v1/models", headers={"X-API-Key": "eg_unknown_key"})

    assert response.status_code == 401

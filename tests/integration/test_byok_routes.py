"""BYOK self-service routes are tenant-scoped and return metadata only."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import config
from app.core.guards import UserSessionIdentity, user_auth_guard
from app.main import app
from app.modules.provider_credentials.provider_credentials_controller import (
    RequireByokRead,
    RequireByokWrite,
)
from app.modules.provider_credentials.provider_credentials_model import (
    ProviderCredential,
)
from app.modules.provider_credentials.provider_credentials_service import (
    ProviderCredentialService,
    get_provider_credential_service,
)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "BYOK_ENABLED", True)
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "route-test-kek")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    ProviderCredential.__table__.create(engine)
    service = ProviderCredentialService(session_factory=sessionmaker(bind=engine))
    saved = dict(app.dependency_overrides)

    def _stub_user() -> UserSessionIdentity:
        return UserSessionIdentity(user_id="user-1", tenant_id="tenant-a")

    app.dependency_overrides[user_auth_guard] = _stub_user
    app.dependency_overrides[RequireByokRead] = _stub_user
    app.dependency_overrides[RequireByokWrite] = _stub_user
    app.dependency_overrides[get_provider_credential_service] = lambda: service
    # No lifespan: startup calls config.load(), which would reset the patched
    # BYOK flags from the environment. These routes need no container services.
    yield TestClient(app)
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)
    engine.dispose()


def test_create_and_list_return_metadata_only(client):
    created = client.post(
        "/api/v1/user/provider-credentials",
        json={"provider": "openai", "label": "prod", "api_key": "sk-1234567890"},
    )
    assert created.status_code == 201
    body = created.json()["response"]
    assert body["key_suffix"] == "7890"
    assert body["tenant_id"] == "tenant-a"
    assert body["is_active"] is True
    assert "ciphertext" not in body and "nonce" not in body
    assert "sk-1234567890" not in created.text

    listed = client.get("/api/v1/user/provider-credentials")
    assert listed.status_code == 200
    rows = listed.json()["response"]
    assert len(rows) == 1
    assert "sk-1234567890" not in listed.text


def test_duplicate_secret_is_conflict(client):
    payload = {"provider": "openai", "label": "prod", "api_key": "sk-duplicate"}
    assert (
        client.post("/api/v1/user/provider-credentials", json=payload).status_code
        == 201
    )
    response = client.post(
        "/api/v1/user/provider-credentials",
        json={**payload, "label": "copy"},
    )
    assert response.status_code == 409


def test_revoke_is_scoped_to_tenant(client):
    created = client.post(
        "/api/v1/user/provider-credentials",
        json={"provider": "openai", "label": "prod", "api_key": "sk-scoped"},
    )
    credential_id = created.json()["response"]["id"]

    # A different authenticated tenant must not be able to revoke it.
    saved = dict(app.dependency_overrides)

    def _other_tenant() -> UserSessionIdentity:
        return UserSessionIdentity(user_id="user-2", tenant_id="tenant-b")

    app.dependency_overrides[user_auth_guard] = _other_tenant
    app.dependency_overrides[RequireByokWrite] = _other_tenant
    try:
        denied = client.delete(f"/api/v1/user/provider-credentials/{credential_id}")
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)
    assert denied.status_code == 404

    revoked = client.delete(f"/api/v1/user/provider-credentials/{credential_id}")
    assert revoked.status_code == 200
    rows = client.get("/api/v1/user/provider-credentials").json()["response"]
    assert rows[0]["is_active"] is False

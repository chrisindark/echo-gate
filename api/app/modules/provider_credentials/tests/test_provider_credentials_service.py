"""Credential service: metadata-only reads, no env fallback, fail-closed errors."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import config
from app.modules.provider_credentials.provider_credentials_model import (
    ProviderCredential,
)
from app.modules.provider_credentials.provider_credentials_service import (
    DuplicateProviderCredentialError,
    ProviderCredentialError,
    ProviderCredentialService,
)


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(config, "BYOK_ENABLED", True)
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "unit-test-kek")
    monkeypatch.setattr(config, "BYOK_LAST_USED_THROTTLE_SECONDS", 300)
    engine = create_engine("sqlite://")
    ProviderCredential.__table__.create(engine)
    yield ProviderCredentialService(session_factory=sessionmaker(bind=engine))
    engine.dispose()


def test_create_lists_metadata_and_resolves(service):
    record = service.create("tenant-a", "openai", "prod", "sk-1234567890")
    assert record.key_suffix == "7890"
    assert record.fingerprint != "sk-1234567890"
    assert record.ciphertext and b"sk-1234567890" not in record.ciphertext

    listed = service.list_metadata("tenant-a")
    assert len(listed) == 1
    assert listed[0].id == record.id
    assert listed[0].key_suffix == "7890"

    resolved = service.resolve_for_call("tenant-a", "openai")
    assert resolved is not None
    assert resolved.credential_id == record.id
    assert resolved.secret == "sk-1234567890"


def test_aliases_share_one_credential_namespace(service):
    service.create("tenant-a", "google-genai", "prod", "sk-gemini-key")
    assert service.resolve_for_call("tenant-a", "gemini").secret == "sk-gemini-key"
    assert service.has_active_for_call("tenant-a", "google-genai") is True


def test_duplicate_secret_is_rejected(service):
    service.create("tenant-a", "openai", "one", "sk-duplicate")
    with pytest.raises(DuplicateProviderCredentialError):
        service.create("tenant-a", "openai", "two", "sk-duplicate")
    assert len(service.list_metadata("tenant-a")) == 1


def test_same_secret_is_allowed_in_a_different_tenant(service):
    service.create("tenant-a", "openai", "prod", "sk-shared")
    other = service.create("tenant-b", "openai", "prod", "sk-shared")
    assert other.id > 0
    assert service.resolve_for_call("tenant-a", "openai").secret == "sk-shared"
    assert service.resolve_for_call("tenant-b", "openai").secret == "sk-shared"


def test_revoked_credential_fails_closed_without_env_fallback(service):
    record = service.create("tenant-a", "openai", "prod", "sk-revoked")
    assert service.revoke(record.id, "tenant-a") is True
    assert service.has_active_for_call("tenant-a", "openai") is False
    with pytest.raises(ProviderCredentialError, match="No active BYOK credential"):
        service.resolve_for_call("tenant-a", "openai")


def test_revoke_is_tenant_scoped(service):
    record = service.create("tenant-a", "openai", "prod", "sk-scoped")
    assert service.revoke(record.id, "tenant-b") is False
    assert service.resolve_for_call("tenant-a", "openai") is not None


def test_missing_credential_returns_none(service):
    assert service.resolve_for_call("tenant-a", "openai") is None
    assert service.has_active_for_call("tenant-a", "openai") is False


def test_tenant_without_credential_never_sees_another_tenants_secret(service):
    service.create("tenant-a", "openai", "prod", "sk-only-a")
    assert service.resolve_for_call("tenant-b", "openai") is None


def test_decryption_failure_fails_closed(service, monkeypatch):
    service.create("tenant-a", "openai", "prod", "sk-encrypted")
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "rotated-away-kek")
    with pytest.raises(ProviderCredentialError, match="cannot be decrypted"):
        service.resolve_for_call("tenant-a", "openai")


def test_disabled_service_never_reads_credentials(service, monkeypatch):
    service.create("tenant-a", "openai", "prod", "sk-hidden")
    monkeypatch.setattr(config, "BYOK_ENABLED", False)
    assert service.resolve_for_call("tenant-a", "openai") is None
    with pytest.raises(ProviderCredentialError, match="not enabled"):
        service.create("tenant-a", "openai", "other", "sk-new")

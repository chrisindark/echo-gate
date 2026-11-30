"""Envelope encryption binds ciphertext to tenant, provider and row id."""

import pytest

from app.core.config import config
from app.modules.provider_credentials.crypto import (
    CredentialDecryptionError,
    decrypt_secret,
    encrypt_secret,
    validate_kek,
)


@pytest.fixture
def kek(monkeypatch):
    monkeypatch.setattr(config, "BYOK_ENABLED", True)
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "unit-test-kek")
    return config


def test_roundtrip(kek):
    ciphertext, nonce, version = encrypt_secret("t1", "openai", 7, "sk-secret")
    assert version == 1
    assert b"sk-secret" not in ciphertext
    assert decrypt_secret("t1", "openai", 7, ciphertext, nonce) == "sk-secret"


def test_ciphertext_cannot_be_transplanted(kek):
    ciphertext, nonce, _ = encrypt_secret("t1", "openai", 7, "sk-secret")
    with pytest.raises(CredentialDecryptionError):
        decrypt_secret("t2", "openai", 7, ciphertext, nonce)
    with pytest.raises(CredentialDecryptionError):
        decrypt_secret("t1", "claude", 7, ciphertext, nonce)
    with pytest.raises(CredentialDecryptionError):
        decrypt_secret("t1", "openai", 8, ciphertext, nonce)


def test_wrong_kek_cannot_decrypt(kek, monkeypatch):
    ciphertext, nonce, _ = encrypt_secret("t1", "openai", 7, "sk-secret")
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "a-different-kek")
    with pytest.raises(CredentialDecryptionError):
        decrypt_secret("t1", "openai", 7, ciphertext, nonce)


def test_enabled_without_kek_fails_startup(monkeypatch):
    monkeypatch.setattr(config, "BYOK_ENABLED", True)
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "")
    with pytest.raises(RuntimeError, match="BYOK_MASTER_KEY"):
        validate_kek()


def test_disabled_feature_does_not_require_kek(monkeypatch):
    monkeypatch.setattr(config, "BYOK_ENABLED", False)
    monkeypatch.setattr(config, "BYOK_MASTER_KEY", "")
    validate_kek()

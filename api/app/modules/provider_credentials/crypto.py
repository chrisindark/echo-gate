"""Envelope encryption for provider credentials.

The key-encryption key (KEK) lives only in the process environment / secret
manager; Postgres stores ciphertext, nonce and key version. AAD binds each
ciphertext to its tenant, provider and row id, so a row copied into another
tenant (or replayed under a different identity) cannot be decrypted.

This defends the database (backups, snapshots, read-only SQL injection). It
does *not* defend against host compromise: anything that can read the process
environment can decrypt. That limitation is documented in ADR 0005.
"""

from __future__ import annotations

import hashlib
import logging
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import config

logger = logging.getLogger(__name__)

KEY_VERSION = 1
_AAD_SEPARATOR = ":"


class CredentialDecryptionError(Exception):
    """A stored credential could not be decrypted with the active KEK."""


def validate_kek() -> None:
    """Fail startup loudly when BYOK is enabled without a KEK."""
    if config.BYOK_ENABLED and not config.BYOK_MASTER_KEY:
        raise RuntimeError(
            "BYOK_ENABLED=true requires BYOK_MASTER_KEY; refusing to start "
            "with credentials that cannot be encrypted."
        )


def _kek() -> bytes:
    """Derive a 32-byte AES key from the configured secret."""
    return hashlib.sha256(config.BYOK_MASTER_KEY.encode("utf-8")).digest()


def _aad(tenant_id: str, provider: str, row_id: int) -> bytes:
    return _AAD_SEPARATOR.join((tenant_id, provider, str(row_id))).encode("utf-8")


def encrypt_secret(
    tenant_id: str, provider: str, row_id: int, secret: str
) -> tuple[bytes, bytes, int]:
    """Return ``(ciphertext, nonce, key_version)`` for one credential secret."""
    if not secret:
        raise ValueError("provider credential secret must not be empty")
    nonce = os.urandom(12)
    ciphertext = AESGCM(_kek()).encrypt(
        nonce, secret.encode("utf-8"), _aad(tenant_id, provider, row_id)
    )
    return ciphertext, nonce, KEY_VERSION


def decrypt_secret(
    tenant_id: str,
    provider: str,
    row_id: int,
    ciphertext: bytes,
    nonce: bytes,
) -> str:
    """Decrypt a credential, raising on tampering or a wrong KEK."""
    try:
        plaintext = AESGCM(_kek()).decrypt(
            nonce, ciphertext, _aad(tenant_id, provider, row_id)
        )
    except (InvalidTag, ValueError) as exc:
        # Never include ciphertext or key material in the error.
        logger.error("Failed to decrypt provider credential row %s", row_id)
        raise CredentialDecryptionError(
            f"Provider credential {row_id} cannot be decrypted"
        ) from exc
    return plaintext.decode("utf-8")

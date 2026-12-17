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


class CredentialRewrapError(Exception):
    """A credential could not be re-encrypted during KEK rotation."""


def validate_kek() -> None:
    """Fail startup loudly when BYOK is enabled without a KEK."""
    if config.BYOK_ENABLED and not config.BYOK_MASTER_KEY:
        raise RuntimeError(
            "BYOK_ENABLED=true requires BYOK_MASTER_KEY; refusing to start "
            "with credentials that cannot be encrypted."
        )


def _kek_for_version(version: int) -> bytes | None:
    """Derive a 32-byte AES key for a specific KEK version.

    Reads ``BYOK_MASTER_KEY_V{version}`` from the environment, falling back to
    ``BYOK_MASTER_KEY`` for version 1. Returns ``None`` when no key is
    configured for that version (caller decides whether that is fatal).
    """
    env_name = f"BYOK_MASTER_KEY_V{version}"
    raw = os.getenv(env_name)
    if raw is None and version == 1:
        raw = config.BYOK_MASTER_KEY
    if not raw:
        return None
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _kek() -> bytes:
    """Derive the active (current-version) 32-byte AES key."""
    key = _kek_for_version(KEY_VERSION)
    if key is None:
        raise RuntimeError("BYOK_MASTER_KEY is not configured; cannot encrypt")
    return key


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
    key_version: int | None = None,
) -> str:
    """Decrypt a credential, raising on tampering or a wrong KEK.

    ``key_version`` selects the KEK used to encrypt the row. When omitted, the
    active KEK is tried first, then every previously configured KEK version so
    credentials encrypted under a retired KEK can still be read during a
    rotation window.
    """
    versions = [key_version] if key_version is not None else [KEY_VERSION]
    # Also try every configured previous KEK version so rotated credentials
    # remain readable until they are rewrapped.
    for v in range(1, KEY_VERSION + 1):
        if v not in versions:
            versions.append(v)

    last_error: Exception | None = None
    for version in versions:
        key = _kek_for_version(version)
        if key is None:
            continue
        try:
            plaintext = AESGCM(key).decrypt(
                nonce, ciphertext, _aad(tenant_id, provider, row_id)
            )
            return plaintext.decode("utf-8")
        except (InvalidTag, ValueError) as exc:
            last_error = exc
            continue

    # Never include ciphertext or key material in the error.
    logger.error("Failed to decrypt provider credential row %s", row_id)
    raise CredentialDecryptionError(
        f"Provider credential {row_id} cannot be decrypted with any configured KEK"
    ) from last_error


def rewrap_secret(
    tenant_id: str,
    provider: str,
    row_id: int,
    ciphertext: bytes,
    nonce: bytes,
    from_version: int,
    to_version: int = KEY_VERSION,
) -> tuple[bytes, bytes, int]:
    """Decrypt with the old KEK and re-encrypt with the new one.

    Returns ``(new_ciphertext, new_nonce, new_key_version)``. Raises
    :class:`CredentialRewrapError` if the old KEK cannot decrypt the row.
    """
    from_key = _kek_for_version(from_version)
    to_key = _kek_for_version(to_version)
    if from_key is None:
        raise CredentialRewrapError(
            f"No KEK configured for version {from_version}; cannot rewrap row {row_id}"
        )
    if to_key is None:
        raise CredentialRewrapError(
            f"No KEK configured for version {to_version}; cannot rewrap row {row_id}"
        )
    try:
        plaintext = AESGCM(from_key).decrypt(
            nonce, ciphertext, _aad(tenant_id, provider, row_id)
        )
    except (InvalidTag, ValueError) as exc:
        logger.error(
            "Failed to decrypt row %s for rewrap from KEK v%d", row_id, from_version
        )
        raise CredentialRewrapError(
            f"Provider credential {row_id} cannot be decrypted with KEK v{from_version}"
        ) from exc
    new_nonce = os.urandom(12)
    new_ciphertext = AESGCM(to_key).encrypt(
        new_nonce, plaintext, _aad(tenant_id, provider, row_id)
    )
    return new_ciphertext, new_nonce, to_version

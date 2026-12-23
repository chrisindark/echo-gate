"""Storage, retrieval and fail-closed resolution of BYOK credentials (ADR 0005).

Secrets enter this module only through :meth:`ProviderCredentialService.create`
and leave only through :meth:`ProviderCredentialService.resolve_for_call`.
Every other path sees metadata: ``key_suffix``, ``fingerprint``, ``is_active``
and timestamps. Nothing here logs a plaintext secret.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import config
from app.core.database import SessionFactory, SessionLocal
from app.core.events import (
    emit_byok_credential_created,
    emit_byok_credential_revoked,
)
from app.core.rls import system_rls_context
from app.modules.provider_credentials.crypto import (
    KEY_VERSION,
    CredentialDecryptionError,
    CredentialRewrapError,
    decrypt_secret,
    encrypt_secret,
    rewrap_secret,
)
from app.modules.provider_credentials.provider_credentials_model import (
    ProviderCredential,
)

logger = logging.getLogger(__name__)


class ProviderCredentialError(Exception):
    """A credential exists but cannot be used. Never fall back to env keys."""


class DuplicateProviderCredentialError(ValueError):
    """The same secret is already stored for this tenant/provider."""


@dataclass(frozen=True)
class ResolvedProviderCredential:
    """One decrypted credential, valid for a single provider call."""

    credential_id: int
    tenant_id: str
    provider: str
    label: str
    key_suffix: str
    secret: str


def normalize_provider(provider: str) -> str:
    """Fold provider aliases onto the stored credential provider name."""
    value = provider.strip().lower()
    return {"google-genai": "gemini", "anthropic": "claude"}.get(value, value)


def fingerprint_secret(secret: str) -> str:
    """One-way duplicate-detection digest; never used to authenticate."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class ProviderCredentialService:
    def __init__(self, session_factory: SessionFactory | Session | None = None) -> None:
        if isinstance(session_factory, Session):
            self._db_session: Session | None = session_factory
            self._session_factory: SessionFactory = SessionLocal
        else:
            self._db_session = None
            self._session_factory = session_factory or SessionLocal

    @contextmanager
    def _get_session(self) -> Generator[Session]:
        if self._db_session is not None:
            yield self._db_session
        else:
            with self._session_factory() as session:
                yield session

    @staticmethod
    def _require_enabled() -> None:
        if not config.BYOK_ENABLED or not config.BYOK_MASTER_KEY:
            raise ProviderCredentialError("BYOK is not enabled for this deployment")

    @staticmethod
    def _validate(provider: str, label: str, secret: str) -> tuple[str, str]:
        provider_name = normalize_provider(provider)
        label_value = label.strip()
        if not provider_name or len(provider_name) > 50:
            raise ValueError("provider must be 1-50 characters")
        if not label_value or len(label_value) > 100:
            raise ValueError("label must be 1-100 characters")
        if not secret or len(secret) > 4096:
            raise ValueError("secret must be 1-4096 characters")
        return provider_name, label_value

    def create(
        self, tenant_id: str, provider: str, label: str, secret: str
    ) -> ProviderCredential:
        """Store a new encrypted credential; return its metadata row."""
        self._require_enabled()
        provider_name, label_value = self._validate(provider, label, secret)
        fingerprint = fingerprint_secret(secret)

        with self._get_session() as session:
            duplicate = session.execute(
                select(ProviderCredential.id).where(
                    ProviderCredential.tenant_id == tenant_id,
                    ProviderCredential.provider == provider_name,
                    ProviderCredential.fingerprint == fingerprint,
                )
            ).first()
            if duplicate is not None:
                raise DuplicateProviderCredentialError(
                    "This credential is already stored for this provider"
                )

            record = ProviderCredential(
                tenant_id=tenant_id,
                provider=provider_name,
                label=label_value,
                key_suffix=secret[-4:],
                fingerprint=fingerprint,
                ciphertext=b"",
                nonce=b"",
                key_version=0,
                is_active=True,
            )
            session.add(record)
            session.flush()  # allocate the id used in AAD
            ciphertext, nonce, key_version = encrypt_secret(
                tenant_id, provider_name, record.id, secret
            )
            record.ciphertext = ciphertext
            record.nonce = nonce
            record.key_version = key_version
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise DuplicateProviderCredentialError(
                    "A credential with this label or secret already exists for this provider"
                ) from exc
            session.refresh(record)

        emit_byok_credential_created(
            credential_id=record.id,
            tenant_id=tenant_id,
            provider=provider_name,
            label=label_value,
            key_suffix=record.key_suffix,
        )
        return record

    def list_metadata(
        self, tenant_id: str, skip: int = 0, limit: int = 100
    ) -> list[ProviderCredential]:
        """List credential metadata for a tenant; never returns ciphertext."""
        with self._get_session() as session:
            stmt = (
                select(ProviderCredential)
                .where(ProviderCredential.tenant_id == tenant_id)
                .order_by(ProviderCredential.id.desc())
                .offset(skip)
                .limit(limit)
            )
            return list(session.execute(stmt).scalars().all())

    def revoke(self, credential_id: int, tenant_id: str) -> bool:
        """Mark a tenant's credential inactive. Idempotent on a revoked row."""
        self._require_enabled()
        with self._get_session() as session:
            record = session.get(ProviderCredential, credential_id)
            if record is None or record.tenant_id != tenant_id:
                return False
            emit_args = (
                record.id,
                record.tenant_id,
                record.provider,
                record.label,
                record.key_suffix,
            )
            if record.is_active:
                record.is_active = False
                record.revoked_at = datetime.now(UTC)
                session.commit()
        emit_byok_credential_revoked(
            credential_id=emit_args[0],
            tenant_id=emit_args[1],
            provider=emit_args[2],
            label=emit_args[3],
            key_suffix=emit_args[4],
        )
        return True

    def has_active_for_call(self, tenant_id: str, provider: str) -> bool:
        """Cheap metadata check used to skip platform quota for BYOK calls."""
        if not config.BYOK_ENABLED:
            return False
        provider_name = normalize_provider(provider)
        with self._get_session() as session:
            return (
                session.execute(
                    select(ProviderCredential.id).where(
                        ProviderCredential.tenant_id == tenant_id,
                        ProviderCredential.provider == provider_name,
                        ProviderCredential.is_active.is_(True),
                    )
                ).first()
                is not None
            )

    def resolve_for_call(
        self, tenant_id: str, provider: str
    ) -> ResolvedProviderCredential | None:
        """Decrypt the tenant's active credential for one provider call.

        ``None`` means the tenant has no credential for this provider, so the
        platform environment credential may be used. A *present but unusable*
        credential raises :class:`ProviderCredentialError`: never silently
        substitute the operator's key and bill them for a tenant's traffic.
        """
        if not config.BYOK_ENABLED:
            return None
        provider_name = normalize_provider(provider)
        with self._get_session() as session:
            rows = list(
                session.execute(
                    select(ProviderCredential)
                    .where(
                        ProviderCredential.tenant_id == tenant_id,
                        ProviderCredential.provider == provider_name,
                    )
                    .order_by(ProviderCredential.id.desc())
                )
                .scalars()
                .all()
            )
            if not rows:
                return None
            active = next((row for row in rows if row.is_active), None)
            if active is None:
                raise ProviderCredentialError(
                    f"No active BYOK credential for provider '{provider_name}'. "
                    "Revoked credentials are not replaced by platform keys."
                )
            try:
                secret = decrypt_secret(
                    tenant_id,
                    provider_name,
                    active.id,
                    active.ciphertext,
                    active.nonce,
                    key_version=active.key_version,
                )
            except CredentialDecryptionError as exc:
                raise ProviderCredentialError(str(exc)) from exc
            resolved = ResolvedProviderCredential(
                credential_id=active.id,
                tenant_id=active.tenant_id,
                provider=active.provider,
                label=active.label,
                key_suffix=active.key_suffix,
                secret=secret,
            )
            self._touch_last_used(active)
            session.commit()
        return resolved

    def rewrap_credential(
        self, credential_id: int, tenant_id: str, to_version: int = KEY_VERSION
    ) -> ProviderCredential:
        """Re-encrypt one credential with a different KEK version.

        Decrypts with the row's current ``key_version`` and re-encrypts with
        ``to_version`` (defaults to the active KEK). Returns the updated row.
        """
        with self._get_session() as session:
            record = session.get(ProviderCredential, credential_id)
            if record is None or record.tenant_id != tenant_id:
                raise ValueError(
                    f"Provider credential {credential_id} not found for tenant {tenant_id}"
                )
            if not record.is_active:
                raise ValueError(
                    f"Provider credential {credential_id} is not active; refusing to rewrap"
                )
            try:
                ciphertext, nonce, key_version = rewrap_secret(
                    tenant_id,
                    record.provider,
                    record.id,
                    record.ciphertext,
                    record.nonce,
                    from_version=record.key_version,
                    to_version=to_version,
                )
            except CredentialRewrapError:
                raise
            record.ciphertext = ciphertext
            record.nonce = nonce
            record.key_version = key_version
            session.commit()
            session.refresh(record)
        return record

    def rewrap_all(
        self, tenant_id: str | None = None, to_version: int = KEY_VERSION
    ) -> tuple[int, int]:
        """Re-encrypt every (optionally tenant-scoped) active credential.

        Returns ``(rewrapped, skipped)`` counts. Skipped rows are those whose
        key version already matches ``to_version`` or that cannot be decrypted
        with any configured KEK.
        """
        self._require_enabled()
        # Cross-tenant operator operation: an admin key request carries the
        # ``anonymous`` RLS context, so the provider_credentials RLS policy
        # would hide every other tenant's rows without the system context.
        with system_rls_context():
            with self._get_session() as session:
                stmt = select(ProviderCredential).where(
                    ProviderCredential.is_active.is_(True)
                )
                if tenant_id is not None:
                    stmt = stmt.where(ProviderCredential.tenant_id == tenant_id)
                rows = list(session.execute(stmt).scalars().all())

            rewrapped = 0
            skipped = 0
            for record in rows:
                if record.key_version == to_version:
                    skipped += 1
                    continue
                try:
                    self.rewrap_credential(
                        record.id, record.tenant_id, to_version=to_version
                    )
                    rewrapped += 1
                except (CredentialRewrapError, ValueError):
                    skipped += 1
            return rewrapped, skipped

    @staticmethod
    def _touch_last_used(record: ProviderCredential) -> None:
        """Throttle the ``last_used_at`` write; no write on every request."""
        now = datetime.now(UTC)
        last = record.last_used_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        if (
            last is not None
            and (datetime.now(UTC) - last).total_seconds()
            < config.BYOK_LAST_USED_THROTTLE_SECONDS
        ):
            return
        record.last_used_at = now
        # An unrelated failure (e.g. a failed event write) must not discard the
        # usage timestamp: this method never raises.
        logger.debug("BYOK credential %s last_used_at updated", record.id)


provider_credential_service = ProviderCredentialService()


def get_provider_credential_service() -> ProviderCredentialService:
    """FastAPI dependency returning the shared credential service."""
    return provider_credential_service

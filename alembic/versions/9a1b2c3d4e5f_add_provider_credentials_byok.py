"""Add provider_credentials table with tenant RLS for BYOK.

Revision ID: 9a1b2c3d4e5f
Revises: f8a9b0c1d2e3
Create Date: 2026-11-30

Envelope-encrypted upstream credentials (ADR 0005). The key-encryption key is
never stored here: the table holds ciphertext, nonce and key version only.
RLS restricts reads/writes to the caller's ``app.current_tenant`` unless the
trusted job context sets ``app.rls_system``.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "9a1b2c3d4e5f"
down_revision: str | None = "f8a9b0c1d2e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "provider_credentials",
        sa.Column("id", sa.Integer(), primary_key=True, index=True),
        sa.Column("tenant_id", sa.String(length=100), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("key_suffix", sa.String(length=4), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "provider", "label", name="uq_provider_credentials_scope"
        ),
    )
    # Fingerprint is duplicate-detection metadata, never an identity: the
    # index is non-unique so two tenants may legitimately store the same key.
    for column in ("tenant_id", "fingerprint", "is_active", "created_at"):
        op.create_index(
            f"ix_provider_credentials_{column}",
            "provider_credentials",
            [column],
            unique=False,
        )
    op.create_index(
        "ix_provider_credentials_scope_fingerprint",
        "provider_credentials",
        ["tenant_id", "provider", "fingerprint"],
        unique=False,
    )

    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}'
            ) THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON provider_credentials TO "{_APP_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE provider_credentials_id_seq TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER TABLE provider_credentials ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE provider_credentials FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY provider_credentials_rls_policy ON provider_credentials
          USING (
            current_setting('app.rls_system', true) = 'on'
            OR tenant_id = current_setting('app.current_tenant', true)
          )
          WITH CHECK (
            current_setting('app.rls_system', true) = 'on'
            OR tenant_id = current_setting('app.current_tenant', true)
          );
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS provider_credentials_rls_policy ON provider_credentials;"
    )
    op.drop_index(
        "ix_provider_credentials_scope_fingerprint", table_name="provider_credentials"
    )
    op.drop_table("provider_credentials")

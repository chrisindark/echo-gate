"""Add idempotency_keys table for the no-Redis idempotency fallback.

Revision ID: e9f0a1b2c3d4
Revises: d7e8f9a0b1c2
Create Date: 2027-01-02

One row per ``(owner_hash, key_hash)`` pair (the hashed owner namespace and
``Idempotency-Key`` header). The claim upsert is a single statement keyed on
the unique constraint so concurrent requests cannot both claim the same key,
and an expired row is re-claimed atomically in place. The table is global — the
hashed key pair is the identity — so RLS is enabled with a permissive policy
for the non-owner application role, matching the llm_quota_counters pattern.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e9f0a1b2c3d4"
down_revision: str | None = "d7e8f9a0b1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("owner_hash", sa.String(length=64), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("body", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "owner_hash", "key_hash", name="uq_idempotency_keys_owner_key"
        ),
    )
    op.create_index(
        "ix_idempotency_keys_expires_at",
        "idempotency_keys",
        ["expires_at"],
        unique=False,
    )

    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}'
            ) THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON idempotency_keys TO "{_APP_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE idempotency_keys_id_seq TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY idempotency_keys_app_policy ON idempotency_keys
          FOR ALL TO "{_APP_ROLE}"
          USING (true)
          WITH CHECK (true);
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS idempotency_keys_app_policy ON idempotency_keys;")
    op.drop_index("ix_idempotency_keys_expires_at", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")

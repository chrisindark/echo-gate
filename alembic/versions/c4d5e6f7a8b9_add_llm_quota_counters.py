"""Add llm_quota_counters table for the no-Redis quota fallback.

Revision ID: c4d5e6f7a8b9
Revises: d7e8f9a0b1c2
Create Date: 2027-01-02

One row per rate-limit bucket (``rpm:``/``tpm:`` key, the same key shape Redis
uses) holding a fixed 60-second window counter. The gateway writes it with a
single ``INSERT ... ON CONFLICT DO UPDATE ... RETURNING`` so concurrent requests
cannot lose increments when Redis is absent. The table is global — the bucket
key is the identity — so RLS is enabled with a permissive policy for the
non-owner application role, matching the admin_audit_log pattern.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4d5e6f7a8b9"
down_revision: str | None = "d7e8f9a0b1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "llm_quota_counters",
        sa.Column("counter_key", sa.String(length=512), primary_key=True),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "count",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_llm_quota_counters_expires_at",
        "llm_quota_counters",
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON llm_quota_counters TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER TABLE llm_quota_counters ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE llm_quota_counters FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY llm_quota_counters_app_policy ON llm_quota_counters
          FOR ALL TO "{_APP_ROLE}"
          USING (true)
          WITH CHECK (true);
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS llm_quota_counters_app_policy ON llm_quota_counters;"
    )
    op.drop_index("ix_llm_quota_counters_expires_at", table_name="llm_quota_counters")
    op.drop_table("llm_quota_counters")

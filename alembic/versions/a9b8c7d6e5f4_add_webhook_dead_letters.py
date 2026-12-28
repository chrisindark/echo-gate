"""Add webhook_dead_letters table for exhausted webhook deliveries (Phase 7.5).

Revision ID: a9b8c7d6e5f4
Revises: f3b4c5d6e7f8
Create Date: 2026-12-24

Global operator table (no tenant_id), like admin_audit_log: webhook destinations
are deployment configuration and failed deliveries are inspected across tenants
by admins with webhooks:read. The application role can SELECT/INSERT; the event
body is already sanitized (no prompt text or credential keys) before insert.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9b8c7d6e5f4"
down_revision: str | None = "f3b4c5d6e7f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "webhook_dead_letters",
        sa.Column("id", sa.Integer(), primary_key=True, index=True),
        sa.Column("delivery_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("event", sa.JSON(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("webhook_url", sa.String(length=512), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
    )
    for column in (
        "delivery_id",
        "event_type",
        "created_at",
        "failed_at",
    ):
        op.create_index(
            f"ix_webhook_dead_letters_{column}",
            "webhook_dead_letters",
            [column],
            unique=False,
        )
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}'
            ) THEN
                GRANT SELECT, INSERT ON webhook_dead_letters TO "{_APP_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE webhook_dead_letters_id_seq TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER TABLE webhook_dead_letters ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE webhook_dead_letters FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY webhook_dead_letters_app_policy ON webhook_dead_letters
          FOR ALL TO "{_APP_ROLE}"
          USING (true)
          WITH CHECK (true);
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS webhook_dead_letters_app_policy ON webhook_dead_letters;"
    )
    op.drop_table("webhook_dead_letters")

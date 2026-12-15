"""Add admin_audit_log table (append-only privileged-action trail).

Revision ID: c9d0e1f2a3b4
Revises: 9a1b2c3d4e5f
Create Date: 2026-12-15

One row per successful mutating request made with a valid admin key (written
by AdminAuditMiddleware). The table is global — no tenant_id — because the
actor is a cross-tenant operator credential, like admin_api_keys. RLS is
enabled with a permissive policy for the application role (access control is
the audit:read scope at the API layer), but the role is granted only
SELECT/INSERT so the trail is append-only at the privilege level.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: str | None = "9a1b2c3d4e5f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "admin_audit_log",
        sa.Column("id", sa.Integer(), primary_key=True, index=True),
        sa.Column("actor_admin_key_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=255), nullable=False),
        sa.Column("target", sa.String(length=512), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    for column in ("actor_admin_key_id", "action", "request_id", "created_at"):
        op.create_index(
            f"ix_admin_audit_log_{column}",
            "admin_audit_log",
            [column],
            unique=False,
        )

    # Append-only: SELECT + INSERT for the application role, deliberately no
    # UPDATE/DELETE. Sequence usage is required for the id default.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}'
            ) THEN
                GRANT SELECT, INSERT ON admin_audit_log TO "{_APP_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE admin_audit_log_id_seq TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER TABLE admin_audit_log ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE admin_audit_log FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY admin_audit_log_app_policy ON admin_audit_log
          FOR ALL TO "{_APP_ROLE}"
          USING (true)
          WITH CHECK (true);
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS admin_audit_log_app_policy ON admin_audit_log;")
    op.drop_table("admin_audit_log")

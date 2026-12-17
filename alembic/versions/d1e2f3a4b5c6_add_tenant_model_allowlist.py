"""Add tenant_model_allowlist table for per-tenant model gating.

Revision ID: d1e2f3a4b5c6
Revises: c9d0e1f2a3b4
Create Date: 2026-12-17

Stores admin-managed per-tenant allowlists of models per provider. When a tenant
has allowlist entries, the effective model set is the intersection of the global
registry and the tenant's allowed rows; tenants without entries fall back to the
global registry. RLS restricts non-system reads/writes to the caller's
``app.current_tenant``.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d1e2f3a4b5c6"
down_revision: str | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "tenant_model_allowlist",
        sa.Column("id", sa.Integer(), primary_key=True, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tenant_id", sa.String(length=100), nullable=False, index=True),
        sa.Column("service", sa.String(length=50), nullable=False, index=True),
        sa.Column("model", sa.String(length=200), nullable=False, index=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.UniqueConstraint(
            "tenant_id", "service", "model", name="uq_tenant_model_allowlist_scope"
        ),
    )

    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}'
            ) THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_model_allowlist TO "{_APP_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE tenant_model_allowlist_id_seq TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )

    op.execute("ALTER TABLE tenant_model_allowlist ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE tenant_model_allowlist FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY tenant_model_allowlist_rls_policy ON tenant_model_allowlist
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
        "DROP POLICY IF EXISTS tenant_model_allowlist_rls_policy ON tenant_model_allowlist;"
    )
    op.drop_constraint(
        "uq_tenant_model_allowlist_scope",
        "tenant_model_allowlist",
        type_="unique",
    )
    op.drop_index(
        "ix_tenant_model_allowlist_model", table_name="tenant_model_allowlist"
    )
    op.drop_index(
        "ix_tenant_model_allowlist_service", table_name="tenant_model_allowlist"
    )
    op.drop_index(
        "ix_tenant_model_allowlist_tenant_id", table_name="tenant_model_allowlist"
    )
    op.drop_table("tenant_model_allowlist")

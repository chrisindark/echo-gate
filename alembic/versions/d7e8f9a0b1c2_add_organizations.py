"""Add organizations and organization_members tables.

Revision ID: d7e8f9a0b1c2
Revises: c2d3e4f5a6b7
Create Date: 2026-12-29

``organizations`` and ``organization_members`` are lookup tables consulted
before a request binds an organisation's ``tenant_id`` into
``app.current_tenant``. They therefore do not use tenant-partitioned RLS;
RLS is explicitly enabled with a permissive policy for the non-owner
application role (``DB_APP_ROLE``), matching the identity-table pattern.

No existing data tables are modified by this migration.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7e8f9a0b1c2"
down_revision: str | None = "c2d3e4f5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(op.f("ix_organizations_id"), "organizations", ["id"], unique=False)
    op.create_index(
        op.f("ix_organizations_tenant_id"),
        "organizations",
        ["tenant_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_organizations_slug"), "organizations", ["slug"], unique=True
    )
    op.create_index(
        op.f("ix_organizations_created_by_user_id"),
        "organizations",
        ["created_by_user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organizations_created_at"),
        "organizations",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "organization_members",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.String(length=20), nullable=False, server_default="active"
        ),
        sa.Column("invited_by_user_id", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("org_id", "user_id", name="uq_org_member_org_user"),
    )
    op.create_index(
        op.f("ix_organization_members_id"),
        "organization_members",
        ["id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_members_org_id"),
        "organization_members",
        ["org_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_members_user_id"),
        "organization_members",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_members_status"),
        "organization_members",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_members_created_at"),
        "organization_members",
        ["created_at"],
        unique=False,
    )

    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_ROLE}'
            ) THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON organizations TO "{_ROLE}";
                GRANT SELECT, INSERT, UPDATE, DELETE ON organization_members TO "{_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE organizations_id_seq TO "{_ROLE}";
                GRANT USAGE, SELECT ON SEQUENCE organization_members_id_seq TO "{_ROLE}";
            END IF;
        END
        $$;
        """
    )

    op.execute("ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE organization_members ENABLE ROW LEVEL SECURITY;")

    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_policies
                WHERE tablename = 'organizations' AND policyname = 'organizations_app_policy'
            ) THEN
                CREATE POLICY organizations_app_policy ON organizations
                    FOR ALL
                    TO "{_ROLE}"
                    USING (true)
                    WITH CHECK (true);
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM pg_policies
                WHERE tablename = 'organization_members' AND policyname = 'organization_members_app_policy'
            ) THEN
                CREATE POLICY organization_members_app_policy ON organization_members
                    FOR ALL
                    TO "{_ROLE}"
                    USING (true)
                    WITH CHECK (true);
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS organization_members_app_policy ON organization_members;"
    )
    op.execute("DROP POLICY IF EXISTS organizations_app_policy ON organizations;")
    op.drop_index(
        op.f("ix_organization_members_created_at"), table_name="organization_members"
    )
    op.drop_index(
        op.f("ix_organization_members_status"), table_name="organization_members"
    )
    op.drop_index(
        op.f("ix_organization_members_user_id"), table_name="organization_members"
    )
    op.drop_index(
        op.f("ix_organization_members_org_id"), table_name="organization_members"
    )
    op.drop_index(op.f("ix_organization_members_id"), table_name="organization_members")
    op.drop_table("organization_members")

    op.drop_index(op.f("ix_organizations_created_at"), table_name="organizations")
    op.drop_index(
        op.f("ix_organizations_created_by_user_id"), table_name="organizations"
    )
    op.drop_index(op.f("ix_organizations_slug"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_tenant_id"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_id"), table_name="organizations")
    op.drop_table("organizations")

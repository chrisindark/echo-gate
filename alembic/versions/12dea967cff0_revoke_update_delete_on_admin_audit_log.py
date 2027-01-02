"""Revoke UPDATE and DELETE on admin_audit_log from the app role.

Revision ID: 12dea967cff0
Revises: ebdd5108d187
Create Date: 2027-01-02 19:36:44.644185

Migration c9d0e1f2a3b4 only ran ``GRANT SELECT, INSERT`` on
``admin_audit_log``, assuming no broader grants existed. On databases whose
schema defines ``ALTER DEFAULT PRIVILEGES ... GRANT SELECT, INSERT, UPDATE,
DELETE ON TABLES TO <app_role>``, ``admin_audit_log`` silently inherited
``UPDATE`` and ``DELETE``, breaking its append-only guarantee.
"""

import os
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "12dea967cff0"
down_revision: str | Sequence[str] | None = "ebdd5108d187"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def upgrade() -> None:
    """Enforce append-only privileges for the application role."""
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}'
            ) THEN
                REVOKE UPDATE, DELETE ON admin_audit_log FROM "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """No-op: do not re-grant UPDATE/DELETE on an append-only audit trail."""
    pass

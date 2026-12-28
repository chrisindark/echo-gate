"""Add composite index for listing conversations by tenant, user, and recency.

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-12-26

``GET /api/v1/conversations`` filters on ``tenant_id`` and ``user_id`` and
orders by ``created_at DESC`` with a limit. The previous single-column indexes
forced a sort over every conversation the user owns; this composite index
serves the filter, ordering, and limit in one ordered index scan.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c2d3e4f5a6b7"
down_revision: str | None = "b1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX_NAME = "ix_conversations_tenant_user_created_at"


def upgrade() -> None:
    op.create_index(
        _INDEX_NAME,
        "conversations",
        ["tenant_id", "user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(_INDEX_NAME, table_name="conversations")

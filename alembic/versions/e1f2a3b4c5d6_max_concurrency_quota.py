"""Add max_concurrency to llm_quota_rules for per-tenant fairness.

Revision ID: a7b8c9d0e1f2_max_concurrency_quota
Revises: d1e2f3a4b5c6
Create Date: 2026-12-17

Adds a nullable max_concurrency column to llm_quota_rules so operators can cap
the number of concurrent in-flight requests per tenant (or per
tenant/provider/model scope). A NULL value means no tenant-specific concurrency
cap beyond the global/provider bulkheads.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e1f2a3b4c5d6_max_concurrency_quota"
down_revision: str | None = "d1e2f3a4b5c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_quota_rules",
        sa.Column("max_concurrency", sa.Integer(), nullable=True),
    )
    op.create_index(
        op.f("ix_llm_quota_rules_max_concurrency"),
        "llm_quota_rules",
        ["max_concurrency"],
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_llm_quota_rules_max_concurrency"),
        table_name="llm_quota_rules",
    )
    op.drop_column("llm_quota_rules", "max_concurrency")

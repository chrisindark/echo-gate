"""Add request/trace attribution metadata to usage and gateway request tables.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-17

Adds ``request_id`` (correlation ID), ``trace_id`` (OpenTelemetry trace id) and
``metadata`` (bounded attribution JSON) to both ``gateway_requests`` and
``llm_usage_logs`` so every request can be joined from trace to usage to audit.
``metadata`` holds caller-supplied attribution tags (customer id, feature,
environment) -- never free-form prompt text.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a3b4c5d6e7"
down_revision: str | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = "echo_gate_app"


def _grant(table: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = '{_APP_ROLE}') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO "{_APP_ROLE}";
            END IF;
        END
        $$;
        """
    )


def upgrade() -> None:
    # gateway_requests
    op.add_column(
        "gateway_requests",
        sa.Column("request_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "gateway_requests",
        sa.Column("trace_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "gateway_requests",
        sa.Column("metadata", sa.JSON(), nullable=True),
    )
    op.create_index(
        op.f("ix_gateway_requests_request_id"),
        "gateway_requests",
        ["request_id"],
    )
    op.create_index(
        op.f("ix_gateway_requests_trace_id"),
        "gateway_requests",
        ["trace_id"],
    )
    _grant("gateway_requests")

    # llm_usage_logs
    op.add_column(
        "llm_usage_logs",
        sa.Column("request_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "llm_usage_logs",
        sa.Column("trace_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "llm_usage_logs",
        sa.Column("metadata", sa.JSON(), nullable=True),
    )
    op.create_index(
        op.f("ix_llm_usage_logs_request_id"),
        "llm_usage_logs",
        ["request_id"],
    )
    op.create_index(
        op.f("ix_llm_usage_logs_trace_id"),
        "llm_usage_logs",
        ["trace_id"],
    )
    _grant("llm_usage_logs")


def downgrade() -> None:
    op.drop_index(op.f("ix_llm_usage_logs_trace_id"), table_name="llm_usage_logs")
    op.drop_index(op.f("ix_llm_usage_logs_request_id"), table_name="llm_usage_logs")
    op.drop_column("llm_usage_logs", "metadata")
    op.drop_column("llm_usage_logs", "trace_id")
    op.drop_column("llm_usage_logs", "request_id")
    op.drop_index(op.f("ix_gateway_requests_trace_id"), table_name="gateway_requests")
    op.drop_index(op.f("ix_gateway_requests_request_id"), table_name="gateway_requests")
    op.drop_column("gateway_requests", "metadata")
    op.drop_column("gateway_requests", "trace_id")
    op.drop_column("gateway_requests", "request_id")

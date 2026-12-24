"""Add Postgres FTS sparse parity for the pgvector cache backend (Phase 9.3).

Revision ID: b1c2d3e4f5a6
Revises: a9b8c7d6e5f4
Create Date: 2026-12-24

Adds ``sparse_document tsvector`` (Postgres ``simple`` text-search config) and
GIN/version indexes to ``llm_cache_vectors``, backfills existing rows, and
stamps the versioned sparse-tokenizer contract ``pg-fts-simple-v1``. The
pgvector backend's RRF lexical branches query this column; rows carrying a
different version are ignored until re-embedded, so a tokenizer change never
mixes contracts.
"""

import os
from collections.abc import Sequence

from alembic import op

revision: str = "b1c2d3e4f5a6"
down_revision: str | None = "a9b8c7d6e5f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")
_SPARSE_VERSION = "pg-fts-simple-v1"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE llm_cache_vectors "
        "ADD COLUMN IF NOT EXISTS sparse_document tsvector"
    )
    op.execute(
        """
        UPDATE llm_cache_vectors
        SET sparse_document = to_tsvector(
            'simple',
            concat_ws(
                ' ',
                NULLIF(system_prompt, ''),
                NULLIF(COALESCE(user_prompt, prompt), '')
            )
        )
        WHERE sparse_document IS NULL
        """
    )
    op.execute(
        f"""
        UPDATE llm_cache_vectors
        SET sparse_embedding_version = '{_SPARSE_VERSION}'
        WHERE sparse_embedding_version IS NULL
           OR sparse_embedding_version <> '{_SPARSE_VERSION}'
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_llm_cache_vectors_sparse_document_gin "
        "ON llm_cache_vectors USING gin (sparse_document)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ix_llm_cache_vectors_sparse_embedding_version "
        "ON llm_cache_vectors (sparse_embedding_version)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_llm_cache_vectors_sparse_embedding_version")
    op.execute("DROP INDEX IF EXISTS ix_llm_cache_vectors_sparse_document_gin")
    op.execute("ALTER TABLE llm_cache_vectors DROP COLUMN IF EXISTS sparse_document")

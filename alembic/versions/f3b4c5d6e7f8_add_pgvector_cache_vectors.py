"""Add the optional pgvector semantic-cache table (ADR 0004, Phase 1).

Revision ID: f3b4c5d6e7f8
Revises: f2a3b4c5d6e7
Create Date: 2026-12-23

Creates the ``llm_cache_vectors`` table used when ``CACHE_BACKEND=pgvector``:
three dense vector columns (``prompt``/``system_prompt``/``user_prompt``) with
HNSW cosine indexes, a unique exact-hash index, payload/scope indexes mirroring
the Qdrant payload indexes, and a tenant RLS policy.

The ``vector`` extension is created here because migrations run as the table
owner/superuser, while the application connects as the non-owner ``DB_APP_ROLE``.
The extension is intentionally not dropped on downgrade (other tables may use
it). Dimension and HNSW parameters are read from ``INFERENCE_EMBEDDING_DIM``,
``PGVECTOR_HNSW_M`` and ``PGVECTOR_HNSW_EF_CONSTRUCTION`` so an embedding-model
change can be migrated with matching DDL; HNSW supports at most 2000 dimensions.
"""

import os
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3b4c5d6e7f8"
down_revision: str | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ROLE = os.getenv("DB_APP_ROLE", "echo_gate_app")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        return int(raw) if raw and raw.strip() else default
    except ValueError:
        return default


def upgrade() -> None:
    dim = _env_int("INFERENCE_EMBEDDING_DIM", 384)
    if not 1 <= dim <= 2000:
        raise ValueError(
            f"pgvector HNSW supports 1..2000 dimensions, got {dim} "
            "(INFERENCE_EMBEDDING_DIM)"
        )
    hnsw_m = max(2, _env_int("PGVECTOR_HNSW_M", 16))
    hnsw_ef_construction = max(4, _env_int("PGVECTOR_HNSW_EF_CONSTRUCTION", 64))

    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS llm_cache_vectors (
            id VARCHAR(36) PRIMARY KEY,
            prompt TEXT NOT NULL,
            system_prompt TEXT,
            user_prompt TEXT,
            response JSONB NOT NULL,
            exact_hash VARCHAR(64),
            tenant_id VARCHAR(100),
            user_id VARCHAR(100),
            session_id VARCHAR(100),
            conversation_id VARCHAR(100),
            model VARCHAR(200),
            service_name VARCHAR(100),
            scope VARCHAR(32) NOT NULL DEFAULT 'GLOBAL',
            entities JSONB,
            time_sensitivity DOUBLE PRECISION,
            intent VARCHAR(100),
            core_operation VARCHAR(255),
            core_subject VARCHAR(255),
            subject_modifier VARCHAR(255),
            action_modifier VARCHAR(255),
            embedding_model VARCHAR(200),
            embedding_version VARCHAR(100),
            sparse_embedding_version VARCHAR(100),
            prompt_version VARCHAR(100),
            intent_prompt_version VARCHAR(100),
            reranker_version VARCHAR(100),
            cacheable BOOLEAN NOT NULL DEFAULT FALSE,
            cache_key_version VARCHAR(100),
            created_at BIGINT,
            expires_at BIGINT,
            provider_cost DOUBLE PRECISION,
            latency_ms INTEGER,
            token_count INTEGER,
            retention_value DOUBLE PRECISION,
            hit_count INTEGER NOT NULL DEFAULT 0,
            response_format_hash VARCHAR(64),
            stop_hash VARCHAR(64),
            completion_tokens INTEGER,
            metadata JSONB,
            prompt_embedding vector({dim}),
            system_prompt_embedding vector({dim}),
            user_prompt_embedding vector({dim})
        )
        """
    )

    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_llm_cache_vectors_exact_hash "
        "ON llm_cache_vectors (exact_hash)"
    )
    for column in (
        "tenant_id",
        "user_id",
        "session_id",
        "conversation_id",
        "scope",
        "model",
        "intent",
        "cacheable",
        "cache_key_version",
        "prompt_version",
        "embedding_model",
        "embedding_version",
        "created_at",
        "expires_at",
        "retention_value",
        "response_format_hash",
        "stop_hash",
    ):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_llm_cache_vectors_{column} "
            f"ON llm_cache_vectors ({column})"
        )

    for column in (
        "prompt_embedding",
        "system_prompt_embedding",
        "user_prompt_embedding",
    ):
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_llm_cache_vectors_{column}_hnsw "
            f"ON llm_cache_vectors USING hnsw ({column} vector_cosine_ops) "
            f"WITH (m = {hnsw_m}, ef_construction = {hnsw_ef_construction})"
        )

    # GLOBAL-scoped entries (tenant_id IS NULL) are shared by design; all
    # tenant-scoped rows are visible only to their tenant unless the trusted
    # system context is active. System-context reads/writes cover admin cache
    # inspection/eviction, tenant erasure, and Celery eviction sweeps.
    op.execute("ALTER TABLE llm_cache_vectors ENABLE ROW LEVEL SECURITY;")
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_policies
                WHERE tablename = 'llm_cache_vectors'
                  AND policyname = 'llm_cache_vectors_tenant_isolation'
            ) THEN
                CREATE POLICY llm_cache_vectors_tenant_isolation
                    ON llm_cache_vectors
                    USING (
                        current_setting('app.rls_system', true) = 'on'
                        OR tenant_id IS NULL
                        OR tenant_id = current_setting('app.current_tenant', true)
                    )
                    WITH CHECK (
                        current_setting('app.rls_system', true) = 'on'
                        OR tenant_id IS NULL
                        OR tenant_id = current_setting('app.current_tenant', true)
                    );
            END IF;
        END
        $$;
        """
    )

    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE llm_cache_vectors "
        f'TO "{_APP_ROLE}";'
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS llm_cache_vectors")

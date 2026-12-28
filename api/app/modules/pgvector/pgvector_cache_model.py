"""SQLAlchemy model for the optional pgvector semantic-cache backend (ADR 0004).

The table mirrors the Qdrant collection payload plus three named dense vectors.
It is created by the Alembic migration (``llm_cache_vectors``) which also
installs the ``vector`` extension, HNSW indexes, and tenant RLS policy.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Float,
    Integer,
    String,
    Text,
)
from sqlalchemy.types import UserDefinedType

from app.core.config import config
from app.core.database import Base

PGVECTOR_CACHE_TABLE = "llm_cache_vectors"


class VectorColumn(UserDefinedType):
    """Minimal ``vector(N)`` type so metadata matches the migration.

    Runtime queries cast text literals (``CAST(:param AS vector)``), so the
    gateway does not require the ``pgvector`` Python adapter at import time.
    """

    cache_ok = True

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return f"vector({self.dim})"

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return "[" + ",".join(str(float(v)) for v in value) + "]"

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return value
        return value


class TSVectorColumn(UserDefinedType):
    """Minimal ``tsvector`` type for the Phase 9.3 Postgres FTS column."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "tsvector"

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return value


class LlmCacheVector(Base):
    __tablename__ = PGVECTOR_CACHE_TABLE

    id = Column(String(36), primary_key=True)
    prompt = Column(Text, nullable=False)
    system_prompt = Column(Text, nullable=True)
    user_prompt = Column(Text, nullable=True)
    response = Column(JSON, nullable=False)

    exact_hash = Column(String(64), nullable=True, unique=True, index=True)
    tenant_id = Column(String(100), nullable=True, index=True)
    user_id = Column(String(100), nullable=True, index=True)
    session_id = Column(String(100), nullable=True, index=True)
    conversation_id = Column(String(100), nullable=True, index=True)
    model = Column(String(200), nullable=True, index=True)
    service_name = Column(String(100), nullable=True)
    scope = Column(String(32), nullable=False, default="GLOBAL", index=True)
    entities = Column(JSON, nullable=True)
    time_sensitivity = Column(Float, nullable=True)
    intent = Column(String(100), nullable=True, index=True)
    core_operation = Column(String(255), nullable=True)
    core_subject = Column(String(255), nullable=True)
    subject_modifier = Column(String(255), nullable=True)
    action_modifier = Column(String(255), nullable=True)

    embedding_model = Column(String(200), nullable=True, index=True)
    embedding_version = Column(String(100), nullable=True, index=True)
    sparse_embedding_version = Column(String(100), nullable=True, index=True)
    sparse_document = Column(TSVectorColumn(), nullable=True)
    prompt_version = Column(String(100), nullable=True, index=True)
    intent_prompt_version = Column(String(100), nullable=True)
    reranker_version = Column(String(100), nullable=True)

    cacheable = Column(Boolean, nullable=False, default=False, index=True)
    cache_key_version = Column(String(100), nullable=True, index=True)
    created_at = Column(BigInteger, nullable=True, index=True)
    expires_at = Column(BigInteger, nullable=True, index=True)

    provider_cost = Column(Float, nullable=True)
    latency_ms = Column(Integer, nullable=True)
    token_count = Column(Integer, nullable=True)
    retention_value = Column(Float, nullable=True, index=True)
    hit_count = Column(Integer, nullable=False, default=0)

    response_format_hash = Column(String(64), nullable=True, index=True)
    stop_hash = Column(String(64), nullable=True, index=True)
    completion_tokens = Column(Integer, nullable=True)

    extra_metadata = Column("metadata", JSON, nullable=True)

    prompt_embedding = Column(
        VectorColumn(config.INFERENCE_EMBEDDING_DIM), nullable=True
    )
    system_prompt_embedding = Column(
        VectorColumn(config.INFERENCE_EMBEDDING_DIM), nullable=True
    )
    user_prompt_embedding = Column(
        VectorColumn(config.INFERENCE_EMBEDDING_DIM), nullable=True
    )

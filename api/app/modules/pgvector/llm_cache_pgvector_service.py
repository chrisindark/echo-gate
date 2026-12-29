"""Optional pgvector semantic-cache backend (ADR 0004, Phase 1 dense-first).

Implements the same narrow cache-backend port as
``LlmCacheCollectionService``: exact hash lookup, dense fast-path and dense
candidate search feeding the reranker, upsert, hit recording, deletion,
tenant purge, and value-aware eviction/retention.

Deliberately *not* implemented in Phase 1: sparse BM25 and RRF fusion. Hybrid
queries degrade to dense-only candidate search by ``query_points_rrf``; the
router still feeds those candidates through the reranker. All failures are
fail-open: reads log and call ``mark_cache_degraded`` exactly like Qdrant.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.cache_backend import (
    CacheFieldEmpty,
    CacheFieldMatch,
    CacheFieldRange,
    CacheFilter,
    build_cache_filter,
)
from app.core.config import config
from app.core.database import SessionLocal
from app.core.degradation import mark_cache_degraded
from app.core.logger import log_latency
from app.core.rls import system_rls_context
from app.modules.pgvector.pgvector_cache_model import PGVECTOR_CACHE_TABLE
from app.modules.qdrant.qdrant_schema import QdrantPayload
from app.modules.qdrant.retention_policy import compute_retention_value

logger = logging.getLogger(__name__)

#: Versioned sparse-tokenizer contract for the pgvector backend (Phase 9.3).
#: Postgres ``simple`` text search is the tokenizer (lowercase + token split,
#: no stemming) and rows are stamped with this version so a future tokenizer
#: change quarantines old sparse documents instead of mixing contracts.
PGVECTOR_SPARSE_TOKENIZER_VERSION = "pg-fts-simple-v1"
PGVECTOR_SPARSE_TEXT_SEARCH_CONFIG = "simple"

MAX_BULK_EVICT_POINTS = 10_000
MAX_HNSW_DIMENSIONS = 2000
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_VECTOR_COLUMNS = {
    None: "prompt_embedding",
    "prompt_embedding": "prompt_embedding",
    "system_prompt_embedding": "system_prompt_embedding",
    "user_prompt_embedding": "user_prompt_embedding",
}

_PAYLOAD_COLUMNS: tuple[str, ...] = (
    "id",
    "prompt",
    "system_prompt",
    "user_prompt",
    "response",
    "exact_hash",
    "tenant_id",
    "user_id",
    "session_id",
    "conversation_id",
    "model",
    "service_name",
    "scope",
    "entities",
    "time_sensitivity",
    "intent",
    "core_operation",
    "core_subject",
    "subject_modifier",
    "action_modifier",
    "embedding_model",
    "embedding_version",
    "sparse_embedding_version",
    "prompt_version",
    "intent_prompt_version",
    "reranker_version",
    "cacheable",
    "cache_key_version",
    "created_at",
    "expires_at",
    "provider_cost",
    "latency_ms",
    "token_count",
    "retention_value",
    "hit_count",
    "response_format_hash",
    "stop_hash",
    "completion_tokens",
    "metadata",
)

_JSON_COLUMNS = frozenset({"response", "entities", "metadata"})
_FILTER_COLUMNS = frozenset(_PAYLOAD_COLUMNS) - {"response", "entities"}

_SELECT_COLUMNS = ", ".join(_PAYLOAD_COLUMNS)

# (column, INSERT values expression). JSONB and vector values are cast from
# bound text parameters so the gateway does not need a pgvector/psycopg type
# adapter registered to write or query vectors.
_INSERT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", ":id"),
    ("prompt", ":prompt"),
    ("system_prompt", ":system_prompt"),
    ("user_prompt", ":user_prompt"),
    ("response", "CAST(:response AS jsonb)"),
    ("exact_hash", ":exact_hash"),
    ("tenant_id", ":tenant_id"),
    ("user_id", ":user_id"),
    ("session_id", ":session_id"),
    ("conversation_id", ":conversation_id"),
    ("model", ":model"),
    ("service_name", ":service_name"),
    ("scope", ":scope"),
    ("entities", "CAST(:entities AS jsonb)"),
    ("time_sensitivity", ":time_sensitivity"),
    ("intent", ":intent"),
    ("core_operation", ":core_operation"),
    ("core_subject", ":core_subject"),
    ("subject_modifier", ":subject_modifier"),
    ("action_modifier", ":action_modifier"),
    ("embedding_model", ":embedding_model"),
    ("embedding_version", ":embedding_version"),
    ("sparse_embedding_version", ":sparse_embedding_version"),
    ("prompt_version", ":prompt_version"),
    ("intent_prompt_version", ":intent_prompt_version"),
    ("reranker_version", ":reranker_version"),
    ("cacheable", ":cacheable"),
    ("cache_key_version", ":cache_key_version"),
    ("created_at", ":created_at"),
    ("expires_at", ":expires_at"),
    ("provider_cost", ":provider_cost"),
    ("latency_ms", ":latency_ms"),
    ("token_count", ":token_count"),
    ("retention_value", ":retention_value"),
    ("hit_count", ":hit_count"),
    ("response_format_hash", ":response_format_hash"),
    ("stop_hash", ":stop_hash"),
    ("completion_tokens", ":completion_tokens"),
    ("metadata", "CAST(:metadata AS jsonb)"),
    ("prompt_embedding", "CAST(:prompt_embedding AS vector)"),
    ("system_prompt_embedding", "CAST(:system_prompt_embedding AS vector)"),
    ("user_prompt_embedding", "CAST(:user_prompt_embedding AS vector)"),
    (
        "sparse_document",
        "to_tsvector('simple', COALESCE(CAST(:sparse_document_text AS text), ''))",
    ),
)


def _maybe_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _read_mappings(result: Any) -> list[dict[str, Any]]:
    return [dict(row) for row in result.mappings().all()]


class PgVectorCacheCollectionService:
    """Dense-first ``CacheBackendPort`` implementation on Postgres/pgvector."""

    backend_name = "pgvector"
    supports_hybrid = True

    def __init__(
        self,
        session_factory: Callable[[], Session] | None = None,
        vector_size: int | None = None,
        table_name: str = PGVECTOR_CACHE_TABLE,
    ) -> None:
        self._session_factory = session_factory or SessionLocal
        self.table_name = table_name
        if not _IDENTIFIER_RE.fullmatch(table_name):
            raise ValueError(f"Invalid pgvector cache table name: {table_name!r}")
        self.vector_size = (
            int(vector_size)
            if vector_size is not None
            else config.INFERENCE_EMBEDDING_DIM
        )
        if not 1 <= self.vector_size <= MAX_HNSW_DIMENSIONS:
            raise ValueError(
                "pgvector HNSW supports at most "
                f"{MAX_HNSW_DIMENSIONS} dimensions, got {self.vector_size}; "
                "use a smaller embedding model or disable the pgvector backend."
            )

    # ------------------------------------------------------------------ config
    @property
    def dense_high_threshold(self) -> float:
        return float(config.PGVECTOR_DENSE_SEARCH_HIGH_THRESHOLD)

    @property
    def hybrid_enabled(self) -> bool:
        return bool(getattr(config, "PGVECTOR_HYBRID_ENABLED", True))

    @property
    def semantic_candidate_threshold(self) -> float:
        if self.hybrid_enabled:
            return float(config.PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE)
        return float(config.PGVECTOR_SEMANTIC_MIN_SCORE)

    @property
    def rrf_k(self) -> int:
        return max(1, int(getattr(config, "PGVECTOR_RRF_K", 60)))

    @property
    def search_limit(self) -> int:
        return int(config.PGVECTOR_SEARCH_LIMIT)

    # ----------------------------------------------------------------- helpers
    @contextmanager
    def _session(self, *, system: bool = False) -> Generator[Session]:
        if system:
            with system_rls_context():
                with self._session_factory() as session:
                    yield session
        else:
            with self._session_factory() as session:
                yield session

    def _vector_column(self, using: str | None) -> str:
        column = _VECTOR_COLUMNS.get(using)
        if column is None:
            raise ValueError(f"Unknown pgvector embedding column: {using!r}")
        return column

    def _vector_param(
        self, vector: list[float] | None, *, validate: bool = True
    ) -> str | None:
        if vector is None:
            return None
        values = list(vector)
        if validate and len(values) != self.vector_size:
            raise ValueError(
                f"Vector dimension mismatch: expected {self.vector_size}, "
                f"got {len(values)}"
            )
        parts: list[str] = []
        for value in values:
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("Embedding vector contains a non-finite value")
            parts.append(repr(number))
        return "[" + ",".join(parts) + "]"

    @staticmethod
    def _bind(params: dict[str, Any], value: Any) -> str:
        name = f"p{len(params)}"
        params[name] = value
        return f":{name}"

    def _column(self, key: str) -> str:
        if key not in _FILTER_COLUMNS:
            raise ValueError(f"Unsupported pgvector cache filter field: {key!r}")
        return key

    def _compile_condition(self, condition: Any, params: dict[str, Any]) -> str:
        if isinstance(condition, CacheFieldMatch):
            column = self._column(condition.key)
            if condition.value is None:
                return f"{column} IS NULL"
            return f"{column} = {self._bind(params, condition.value)}"
        if isinstance(condition, CacheFieldRange):
            column = self._column(condition.key)
            clauses: list[str] = []
            for attr, operator in (
                ("lt", "<"),
                ("lte", "<="),
                ("gt", ">"),
                ("gte", ">="),
            ):
                bound = getattr(condition, attr)
                if bound is not None:
                    clauses.append(f"{column} {operator} {self._bind(params, bound)}")
            return " AND ".join(clauses) if clauses else "TRUE"
        if isinstance(condition, CacheFieldEmpty):
            column = self._column(condition.key)
            return f"({column} IS NULL OR CAST({column} AS TEXT) = '')"
        if isinstance(condition, CacheFilter):
            return self._compile_filter(condition, params)
        raise ValueError(f"Unsupported cache filter condition: {condition!r}")

    def _compile_filter(self, query_filter: CacheFilter, params: dict[str, Any]) -> str:
        must_parts = [
            f"({self._compile_condition(cond, params)})" for cond in query_filter.must
        ]
        should_parts = [
            f"({self._compile_condition(cond, params)})" for cond in query_filter.should
        ]
        must_sql = " AND ".join(must_parts) if must_parts else "TRUE"
        if should_parts:
            should_sql = " OR ".join(should_parts)
            return f"({must_sql}) AND ({should_sql})"
        return f"({must_sql})"

    def _resolve_filter(
        self,
        query_filter: CacheFilter | None,
        filter_payload: dict[str, Any] | None,
    ) -> CacheFilter | None:
        if query_filter is None and filter_payload:
            return build_cache_filter(filter_payload)
        return query_filter

    @staticmethod
    def _row_to_payload(row: dict[str, Any]) -> dict[str, Any]:
        metadata = _maybe_json(row.get("metadata"))
        if not isinstance(metadata, dict):
            metadata = {}
        payload: dict[str, Any] = {}
        for column in _PAYLOAD_COLUMNS:
            if column in ("id", "metadata"):
                continue
            value = row.get(column)
            if column in _JSON_COLUMNS:
                value = _maybe_json(value)
            if value is not None:
                payload[column] = value
        if "entities" in payload and payload["entities"] is None:
            payload["entities"] = []
        if "hit_count" in payload:
            payload["hit_count"] = int(payload["hit_count"] or 0)
        payload.update({k: v for k, v in metadata.items() if k not in payload})
        return payload

    @classmethod
    def _row_to_match(
        cls, row: dict[str, Any], *, include_score: bool = False
    ) -> dict[str, Any]:
        match: dict[str, Any] = {
            "payload": cls._row_to_payload(row),
            "score": None,
            "id": str(row.get("id")),
        }
        if include_score:
            score = row.get("score")
            match["score"] = float(score) if score is not None else None
        return match

    # ------------------------------------------------------------- async views
    async def search_exact_async(
        self, exact_hash: str, tenant_id: str | None = None
    ) -> tuple[dict[str, Any] | None, str | None]:
        return await asyncio.to_thread(
            self.search_exact, exact_hash, tenant_id=tenant_id
        )

    async def search_by_exact_hash_async(
        self,
        exact_hash: str,
        filter_payload: dict[str, Any] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            self.search_by_exact_hash,
            exact_hash,
            filter_payload=filter_payload,
            limit=limit,
        )

    async def query_points_rrf_async(self, **kwargs: Any) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.query_points_rrf, **kwargs)

    async def query_points_dense_async(self, **kwargs: Any) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.query_points_dense, **kwargs)

    async def upsert_async(self, **kwargs: Any) -> str | None:
        return await asyncio.to_thread(self.upsert, **kwargs)

    async def delete_point_async(self, point_id: str) -> bool:
        return await asyncio.to_thread(self.delete_point, point_id)

    async def record_hit_async(self, point_id: str) -> bool:
        return await asyncio.to_thread(self.record_hit, point_id)

    async def bulk_evict_async(self, **kwargs: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self.bulk_evict, **kwargs)

    async def delete_expired_async(self) -> None:
        await asyncio.to_thread(self.delete_expired)

    async def ensure_indexes_async(self) -> None:
        await asyncio.to_thread(self.ensure_indexes)

    async def aclose(self) -> None:
        return None

    def close(self) -> None:
        return None

    # ----------------------------------------------------------- exact lookup
    @log_latency()
    def search_exact(
        self, exact_hash: str, tenant_id: str | None = None
    ) -> tuple[dict[str, Any] | None, str | None]:
        try:
            now = int(time.time())
            params: dict[str, Any] = {"exact_hash": exact_hash, "now": now}
            where = (
                "exact_hash = :exact_hash AND cacheable IS TRUE AND expires_at >= :now"
            )
            if tenant_id:
                where += " AND tenant_id = :tenant_id"
                params["tenant_id"] = tenant_id
            sql = (
                f"SELECT {_SELECT_COLUMNS} FROM {self.table_name} WHERE {where} LIMIT 1"
            )
            with self._session() as session:
                rows = _read_mappings(session.execute(text(sql), params))
            if rows:
                logger.info("Exact search hit in pgvector!")
                return self._row_to_payload(rows[0]), str(rows[0]["id"])
            return None, None
        except Exception:
            logger.exception("Failed to search exact in pgvector")
            mark_cache_degraded("pgvector_exact_search_failed")
            return None, None

    def search_by_exact_hash(
        self,
        exact_hash: str,
        filter_payload: dict[str, Any] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        conditions: list[Any] = [CacheFieldMatch(key="exact_hash", value=exact_hash)]
        extra = build_cache_filter(filter_payload)
        if extra is not None:
            conditions.extend(extra.must)
        params: dict[str, Any] = {}
        where = self._compile_filter(CacheFilter(must=tuple(conditions)), params)
        params["limit"] = int(limit)
        sql = (
            f"SELECT {_SELECT_COLUMNS} FROM {self.table_name} "
            f"WHERE {where} LIMIT :limit"
        )
        with self._session(system=True) as session:
            rows = _read_mappings(session.execute(text(sql), params))
        return [self._row_to_match(row) for row in rows]

    @staticmethod
    def _build_sparse_document_text(
        system_prompt: str | None,
        user_prompt: str | None,
        prompt: str | None,
    ) -> str:
        parts: list[str] = []
        for part in (system_prompt, user_prompt or prompt):
            if part and part.strip() and part.strip() not in parts:
                parts.append(part.strip())
        return " ".join(parts)

    @staticmethod
    def _tsquery_sql() -> str:
        """OR-of-lexemes tsquery expression over the bound ``:sparse_q``."""
        config_name = PGVECTOR_SPARSE_TEXT_SEARCH_CONFIG
        return (
            f"to_tsquery('{config_name}', "
            f"replace(plainto_tsquery('{config_name}', "
            "CAST(:sparse_q AS text))::text, ' & ', ' | '))"
        )

    def _query_sparse_rows(
        self,
        *,
        query_text: str | None,
        query_filter: CacheFilter | None,
        filter_payload: dict[str, Any] | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Lexical Postgres FTS branch ranked by ``ts_rank_cd``."""
        if not query_text or not query_text.strip():
            return []
        tsquery = self._tsquery_sql()
        params: dict[str, Any] = {
            "sparse_q": query_text.strip(),
            "limit": int(limit),
            "sparse_version": PGVECTOR_SPARSE_TOKENIZER_VERSION,
        }
        resolved_filter = self._resolve_filter(query_filter, filter_payload)
        where_parts = [
            "sparse_document IS NOT NULL",
            "sparse_embedding_version = :sparse_version",
            f"sparse_document @@ {tsquery}",
        ]
        if resolved_filter is not None:
            where_parts.append(self._compile_filter(resolved_filter, params))
        where_sql = " AND ".join(where_parts)
        sql = (
            f"SELECT {_SELECT_COLUMNS}, "
            f"ts_rank_cd(sparse_document, {tsquery}) AS score "
            f"FROM {self.table_name} "
            f"WHERE {where_sql} "
            "ORDER BY score DESC LIMIT :limit"
        )
        with self._session() as session:
            rows = _read_mappings(session.execute(text(sql), params))
        return [self._row_to_match(row, include_score=True) for row in rows]

    # ---------------------------------------------------------- dense queries
    def _query_dense_rows(
        self,
        *,
        using: str | None,
        vector: list[float],
        query_filter: CacheFilter | None,
        filter_payload: dict[str, Any] | None,
        limit: int,
        score_threshold: float | None,
    ) -> list[dict[str, Any]]:
        column = self._vector_column(using)
        query_literal = self._vector_param(vector, validate=False)
        params: dict[str, Any] = {"q": query_literal, "limit": int(limit)}
        resolved_filter = self._resolve_filter(query_filter, filter_payload)
        where_parts = ["TRUE"]
        if resolved_filter is not None:
            where_parts.append(self._compile_filter(resolved_filter, params))
        if score_threshold is not None:
            where_parts.append(
                f"(1 - ({column} <=> CAST(:q AS vector))) >= :score_threshold"
            )
            params["score_threshold"] = float(score_threshold)
        where_sql = " AND ".join(where_parts)
        sql = (
            f"SELECT {_SELECT_COLUMNS}, "
            f"(1 - ({column} <=> CAST(:q AS vector))) AS score "
            f"FROM {self.table_name} "
            f"WHERE {column} IS NOT NULL AND {where_sql} "
            f"ORDER BY {column} <=> CAST(:q AS vector) "
            "LIMIT :limit"
        )
        with self._session() as session:
            rows = _read_mappings(session.execute(text(sql), params))
        return [self._row_to_match(row, include_score=True) for row in rows]

    @log_latency()
    def query_points_dense(
        self,
        vector: list[float] | None = None,
        using: str | None = None,
        filter_payload: dict[str, Any] | None = None,
        query_filter: CacheFilter | None = None,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> list[dict[str, Any]]:
        try:
            if not vector:
                return []
            return self._query_dense_rows(
                using=using,
                vector=vector,
                query_filter=query_filter,
                filter_payload=filter_payload,
                limit=limit,
                score_threshold=score_threshold,
            )
        except Exception:
            logger.exception("Failed to search dense in pgvector")
            mark_cache_degraded("pgvector_dense_search_failed")
            return []

    @log_latency()
    def query_points_rrf(
        self,
        system_prompt_vector: list[float] | None = None,
        system_prompt_sparse: dict[str, list] | None = None,
        user_prompt_vector: list[float] | None = None,
        user_prompt_sparse: dict[str, list] | None = None,
        system_prompt_text: str | None = None,
        user_prompt_text: str | None = None,
        filter_payload: dict[str, Any] | None = None,
        query_filter: CacheFilter | None = None,
        limit: int = 10,
        score_threshold: float | None = None,
        prefetch_score_threshold: float | None = None,
    ) -> list[dict[str, Any]]:
        """Hybrid dense + Postgres-FTS search with RRF fusion (Phase 9.3).

        When ``PGVECTOR_HYBRID_ENABLED`` is true and query text is provided, the
        system/user dense branches are fused with lexical Postgres FTS branches
        (``sparse_document @@ tsquery`` ranked by ``ts_rank_cd``) using
        reciprocal-rank fusion with ``PGVECTOR_RRF_K``. Without text (older
        callers or hybrid disabled) the dense branches merge by max cosine,
        preserving the Phase 1 dense-first contract. ``sparse_*`` dicts remain
        accepted for port parity; the pgvector sparse contract is versioned
        Postgres FTS (``PGVECTOR_SPARSE_TOKENIZER_VERSION``), not fastembed BM25.
        """
        try:
            dense_branches: list[tuple[str, list[float]]] = []
            if system_prompt_vector:
                dense_branches.append(("system_prompt_embedding", system_prompt_vector))
            if user_prompt_vector:
                dense_branches.append(("user_prompt_embedding", user_prompt_vector))
            sparse_branches: list[tuple[str, str]] = []
            if self.hybrid_enabled:
                if system_prompt_text and system_prompt_text.strip():
                    sparse_branches.append(("system_prompt_bm25", system_prompt_text))
                if user_prompt_text and user_prompt_text.strip():
                    sparse_branches.append(("user_prompt_bm25", user_prompt_text))
            if not dense_branches and not sparse_branches:
                return []

            resolved_filter = self._resolve_filter(query_filter, filter_payload)
            branch_limit = max(int(limit) * 2, int(limit))
            branch_rows: list[list[dict[str, Any]]] = []
            for using, vector in dense_branches:
                branch_rows.append(
                    self._query_dense_rows(
                        using=using,
                        vector=vector,
                        query_filter=resolved_filter,
                        filter_payload=None,
                        limit=branch_limit,
                        score_threshold=prefetch_score_threshold,
                    )
                )
            for _using, query_text in sparse_branches:
                branch_rows.append(
                    self._query_sparse_rows(
                        query_text=query_text,
                        query_filter=resolved_filter,
                        filter_payload=None,
                        limit=branch_limit,
                    )
                )

            if sparse_branches:
                # Reciprocal-rank fusion mirrors Qdrant's Fusion.RRF contract;
                # scores are rank-based (1/(k+rank) per branch), not cosine.
                k = self.rrf_k
                fused: dict[str, dict[str, Any]] = {}
                for rows in branch_rows:
                    for rank, match in enumerate(rows, start=1):
                        point_id = match["id"]
                        contribution = 1.0 / (k + rank)
                        existing = fused.get(point_id)
                        if existing is None:
                            fused[point_id] = {**match, "score": contribution}
                        else:
                            existing["score"] = (
                                float(existing.get("score") or 0.0) + contribution
                            )
                results = sorted(
                    fused.values(),
                    key=lambda item: float(item.get("score") or 0.0),
                    reverse=True,
                )
                if score_threshold is not None:
                    results = [
                        match
                        for match in results
                        if float(match.get("score") or 0.0) >= float(score_threshold)
                    ]
                return results[: int(limit)]

            # Dense-only fallback when hybrid is disabled or no query text.
            merged: dict[str, dict[str, Any]] = {}
            for rows in branch_rows:
                for match in rows:
                    existing = merged.get(match["id"])
                    if existing is None or (
                        match["score"] is not None
                        and (
                            existing["score"] is None
                            or match["score"] > existing["score"]
                        )
                    ):
                        merged[match["id"]] = match
            results = sorted(
                merged.values(),
                key=lambda item: item["score"] if item["score"] is not None else -1.0,
                reverse=True,
            )
            if score_threshold is not None:
                results = [
                    match
                    for match in results
                    if match["score"] is not None
                    and match["score"] >= float(score_threshold)
                ]
            return results[: int(limit)]
        except Exception:
            logger.exception("Failed to search semantic in pgvector")
            mark_cache_degraded("pgvector_semantic_search_failed")
            return []

    # ------------------------------------------------------------------ writes
    @log_latency()
    def upsert(
        self,
        prompt: str,
        response: dict[str, Any],
        system_prompt_vector: list[float] | None = None,
        system_prompt_sparse: dict[str, list] | None = None,
        user_prompt_vector: list[float] | None = None,
        user_prompt_sparse: dict[str, list] | None = None,
        prompt_vector: list[float] | None = None,
        prompt_sparse: dict[str, list] | None = None,
        system_prompt: str | None = None,
        user_prompt: str | None = None,
        exact_hash: str | None = None,
        tenant_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        conversation_id: str | None = None,
        model: str | None = None,
        service_name: str | None = None,
        scope: str = "GLOBAL",
        entities: list[str] | None = None,
        time_sensitivity: float | None = None,
        intent: str | None = None,
        core_operation: str | None = None,
        core_subject: str | None = None,
        embedding_model: str | None = None,
        embedding_version: str | None = None,
        cacheable: bool = False,
        cache_key_version: str | None = None,
        metadata: dict[str, Any] | None = None,
        created_at: int | None = None,
        expires_at: int | None = None,
        provider_cost: float | None = None,
        latency_ms: int | None = None,
        token_count: int | None = None,
        retention_value: float | None = None,
    ) -> str | None:
        try:
            point_id = str(uuid.uuid4())
            payload_obj = QdrantPayload(
                prompt=prompt,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response=response,
                exact_hash=exact_hash,
                model=model,
                service_name=service_name,
                scope=scope,
                entities=entities or [],
                time_sensitivity=time_sensitivity,
                intent=intent,
                core_operation=core_operation,
                core_subject=core_subject,
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
                conversation_id=conversation_id,
                embedding_model=embedding_model,
                embedding_version=embedding_version,
                cacheable=cacheable,
                cache_key_version=cache_key_version,
                created_at=created_at,
                expires_at=expires_at,
                provider_cost=provider_cost,
                latency_ms=latency_ms,
                token_count=token_count,
                retention_value=retention_value,
                metadata=metadata,
            )
            payload = payload_obj.to_qdrant_dict()

            params: dict[str, Any] = {
                "id": point_id,
                "response": json.dumps(response),
                "entities": json.dumps(payload.get("entities") or []),
                "metadata": json.dumps(metadata or {}),
                "scope": payload.get("scope") or "GLOBAL",
                "cacheable": bool(payload.get("cacheable", False)),
                "hit_count": int(payload.get("hit_count") or 0),
                "prompt_embedding": self._vector_param(prompt_vector),
                "system_prompt_embedding": self._vector_param(system_prompt_vector),
                "user_prompt_embedding": self._vector_param(user_prompt_vector),
            }
            for column in (
                "prompt",
                "system_prompt",
                "user_prompt",
                "exact_hash",
                "tenant_id",
                "user_id",
                "session_id",
                "conversation_id",
                "model",
                "service_name",
                "time_sensitivity",
                "intent",
                "core_operation",
                "core_subject",
                "subject_modifier",
                "action_modifier",
                "embedding_model",
                "embedding_version",
                "sparse_embedding_version",
                "prompt_version",
                "intent_prompt_version",
                "reranker_version",
                "cache_key_version",
                "created_at",
                "expires_at",
                "provider_cost",
                "latency_ms",
                "token_count",
                "retention_value",
                "response_format_hash",
                "stop_hash",
                "completion_tokens",
            ):
                params[column] = payload.get(column)

            params["sparse_document_text"] = self._build_sparse_document_text(
                system_prompt, user_prompt, prompt
            )
            params["sparse_embedding_version"] = PGVECTOR_SPARSE_TOKENIZER_VERSION

            columns_sql = ", ".join(column for column, _ in _INSERT_COLUMNS)
            values_sql = ", ".join(expr for _, expr in _INSERT_COLUMNS)
            updates_sql = ", ".join(
                f"{column} = EXCLUDED.{column}"
                for column, _ in _INSERT_COLUMNS
                if column not in ("id", "exact_hash")
            )
            sql = (
                f"INSERT INTO {self.table_name} ({columns_sql}) "
                f"VALUES ({values_sql}) "
                "ON CONFLICT (exact_hash) DO UPDATE SET "
                f"{updates_sql} RETURNING id"
            )
            with self._session() as session:
                result = session.execute(text(sql), params)
                row = result.mappings().first()
                session.commit()
            saved_id = str(row["id"]) if row and row.get("id") else point_id
            logger.info(
                f"Asynchronously saved response to pgvector with ID: {saved_id}"
            )
            return saved_id
        except Exception:
            logger.exception("Failed to save to pgvector")
            return None

    @log_latency()
    def delete_point(self, point_id: str) -> bool:
        try:
            logger.info(
                "Evicting point %s from pgvector table %s",
                point_id,
                self.table_name,
            )
            with self._session() as session:
                session.execute(
                    text(f"DELETE FROM {self.table_name} WHERE id = :id"),
                    {"id": point_id},
                )
                session.commit()
            logger.info("Successfully evicted point %s from pgvector", point_id)
            return True
        except Exception:
            logger.exception("Failed to delete point %s from pgvector", point_id)
            return False

    def record_hit(self, point_id: str) -> bool:
        try:
            with self._session() as session:
                row = (
                    session.execute(
                        text(
                            "SELECT provider_cost, latency_ms, token_count, "
                            f"hit_count FROM {self.table_name} "
                            "WHERE id = :id FOR UPDATE"
                        ),
                        {"id": point_id},
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    logger.debug(
                        "Cache hit on unknown point %s; skipping increment",
                        point_id,
                    )
                    return False
                hit_count = int(row.get("hit_count") or 0) + 1
                retention_value = compute_retention_value(
                    row.get("provider_cost"),
                    row.get("latency_ms"),
                    row.get("token_count"),
                    hit_count,
                )
                session.execute(
                    text(
                        f"UPDATE {self.table_name} SET hit_count = :hit_count, "
                        "retention_value = :retention_value WHERE id = :id"
                    ),
                    {
                        "id": point_id,
                        "hit_count": hit_count,
                        "retention_value": retention_value,
                    },
                )
                session.commit()
            logger.debug(
                "Recorded cache hit %s for point %s (retention_value=%.3f)",
                hit_count,
                point_id,
                retention_value,
            )
            return True
        except Exception:
            logger.warning("Failed to record cache hit for point %s", point_id)
            return False

    # ---------------------------------------------------------------- eviction
    def list_tenant_ids(
        self, *, prefix: str = "org_", max_tenants: int = 10_000
    ) -> set[str]:
        """Return distinct cache tenant_ids starting with ``prefix`` (bounded)."""
        try:
            prefix = str(prefix)
            if not prefix:
                return set()
            limit = max(1, int(max_tenants))
            with self._session(system=True) as session:
                rows = _read_mappings(
                    session.execute(
                        text(
                            f"SELECT DISTINCT tenant_id FROM {self.table_name} "
                            "WHERE tenant_id IS NOT NULL "
                            "AND LEFT(tenant_id, :prefix_len) = :prefix "
                            "LIMIT :max_tenants"
                        ),
                        {
                            "prefix_len": len(prefix),
                            "prefix": prefix,
                            "max_tenants": limit,
                        },
                    )
                )
            if len(rows) >= limit:
                logger.warning(
                    "Pgvector tenant scan hit max_tenants=%s; results may be partial",
                    limit,
                )
            return {str(row["tenant_id"]) for row in rows if row.get("tenant_id")}
        except Exception:
            logger.exception("Failed to list tenant ids from pgvector cache")
            raise

    def purge_tenant(
        self,
        *,
        tenant_id: str,
        dry_run: bool = True,
        batch_size: int = MAX_BULK_EVICT_POINTS,
        now: int | None = None,
    ) -> dict[str, Any]:
        if not tenant_id or not str(tenant_id).strip():
            raise ValueError("tenant_id is required")
        tenant_id = str(tenant_id).strip()
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")

        with self._session(system=True) as session:
            matched = int(
                session.execute(
                    text(
                        f"SELECT COUNT(*) FROM {self.table_name} "
                        "WHERE tenant_id = :tenant_id"
                    ),
                    {"tenant_id": tenant_id},
                ).scalar()
                or 0
            )
            if dry_run or matched == 0:
                return {
                    "matched": matched,
                    "deleted": 0,
                    "point_ids": [],
                    "exact_hashes": [],
                }
            deleted = 0
            point_ids: list[str] = []
            exact_hashes: list[str] = []
            while True:
                rows = _read_mappings(
                    session.execute(
                        text(
                            f"DELETE FROM {self.table_name} WHERE id IN "
                            "(SELECT id FROM "
                            f"{self.table_name} WHERE tenant_id = :tenant_id "
                            "ORDER BY id LIMIT :batch_size) "
                            "RETURNING id, exact_hash"
                        ),
                        {"tenant_id": tenant_id, "batch_size": int(batch_size)},
                    )
                )
                session.commit()
                if not rows:
                    break
                point_ids.extend(str(row["id"]) for row in rows)
                exact_hashes.extend(
                    row["exact_hash"] for row in rows if row.get("exact_hash")
                )
                deleted += len(rows)
                if len(rows) < batch_size:
                    break
            return {
                "matched": matched,
                "deleted": deleted,
                "point_ids": point_ids,
                "exact_hashes": list(dict.fromkeys(exact_hashes)),
            }

    def bulk_evict(
        self,
        *,
        intent: str | None = None,
        model: str | None = None,
        scope: str | None = None,
        tenant_id: str | None = None,
        older_than_days: float | None = None,
        expired_only: bool = False,
        limit: int = MAX_BULK_EVICT_POINTS,
        dry_run: bool = True,
        now: int | None = None,
    ) -> dict[str, Any]:
        if now is None:
            now = int(time.time())

        conditions: list[Any] = []
        for key, value in (
            ("intent", intent),
            ("model", model),
            ("scope", scope),
            ("tenant_id", tenant_id),
        ):
            if value:
                conditions.append(CacheFieldMatch(key=key, value=value))
        if older_than_days is not None:
            if older_than_days <= 0:
                raise ValueError("older_than_days must be positive")
            conditions.append(
                CacheFieldRange(
                    key="created_at",
                    lt=int(now - older_than_days * 86400),
                )
            )
        if expired_only:
            conditions.append(CacheFieldRange(key="expires_at", lt=now))
        if not conditions:
            raise ValueError("bulk eviction requires at least one filter")

        params: dict[str, Any] = {}
        where = self._compile_filter(CacheFilter(must=tuple(conditions)), params)
        with self._session(system=True) as session:
            matched = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM {self.table_name} WHERE {where}"),
                    params,
                ).scalar()
                or 0
            )
            if dry_run or matched == 0:
                return {
                    "matched": matched,
                    "deleted": 0,
                    "point_ids": [],
                    "exact_hashes": [],
                }
            if matched > limit:
                raise ValueError(
                    f"filter matches {matched} entries, above the {limit} limit; "
                    "narrow the filter or raise the limit"
                )
            select_params = dict(params)
            select_params["limit"] = matched
            rows = _read_mappings(
                session.execute(
                    text(
                        f"SELECT id, exact_hash FROM {self.table_name} "
                        f"WHERE {where} LIMIT :limit"
                    ),
                    select_params,
                )
            )
            point_ids = [str(row["id"]) for row in rows]
            exact_hashes = list(
                {row["exact_hash"] for row in rows if row.get("exact_hash")}
            )
            logger.info(
                "Bulk eviction from '%s': %s row(s) matching %s",
                self.table_name,
                matched,
                {
                    "intent": intent,
                    "model": model,
                    "scope": scope,
                    "tenant_id": tenant_id,
                    "older_than_days": older_than_days,
                    "expired_only": expired_only,
                },
            )
            session.execute(
                text(f"DELETE FROM {self.table_name} WHERE {where}"),
                params,
            )
            session.commit()
            return {
                "matched": matched,
                "deleted": matched,
                "point_ids": point_ids,
                "exact_hashes": exact_hashes,
            }

    def evict_expired(self) -> None:
        now = int(time.time())
        with self._session(system=True) as session:
            if not config.CACHE_RETENTION_ENABLED:
                logger.info(f"Deleting pgvector cache rows where expires_at < {now}")
                session.execute(
                    text(f"DELETE FROM {self.table_name} WHERE expires_at < :now"),
                    {"now": now},
                )
                session.commit()
                return

            threshold = config.CACHE_RETENTION_PROTECT_THRESHOLD
            logger.info(
                "Evicting expired pgvector rows with retention_value < %s "
                "(expires_at < %s)",
                threshold,
                now,
            )
            session.execute(
                text(
                    f"DELETE FROM {self.table_name} "
                    "WHERE expires_at < :now "
                    "AND (retention_value < :threshold "
                    "OR retention_value IS NULL)"
                ),
                {"now": now, "threshold": threshold},
            )
            grace_cutoff = now - config.CACHE_RETENTION_GRACE_PERIOD_SECONDS
            logger.info(
                "Evicting protected pgvector rows past the grace period "
                "(expires_at < %s)",
                grace_cutoff,
            )
            session.execute(
                text(f"DELETE FROM {self.table_name} WHERE expires_at < :grace_cutoff"),
                {"grace_cutoff": grace_cutoff},
            )
            session.commit()

    def evict_over_capacity(self) -> int:
        max_points = config.CACHE_RETENTION_MAX_POINTS
        if max_points <= 0:
            return 0
        with self._session(system=True) as session:
            total = int(
                session.execute(
                    text(f"SELECT COUNT(*) FROM {self.table_name}")
                ).scalar()
                or 0
            )
            overflow = total - max_points
            if overflow <= 0:
                return 0
            batch_size = min(overflow, 1000)
            rows = _read_mappings(
                session.execute(
                    text(
                        f"DELETE FROM {self.table_name} WHERE id IN "
                        "(SELECT id FROM "
                        f"{self.table_name} "
                        "ORDER BY COALESCE(retention_value, 0) ASC, "
                        "created_at ASC NULLS FIRST LIMIT :batch_size) "
                        "RETURNING id"
                    ),
                    {"batch_size": batch_size},
                )
            )
            session.commit()
            evicted = len(rows)
            if evicted:
                logger.info(
                    "Evicted %s low-value row(s) from '%s' to enforce max_points=%s",
                    evicted,
                    self.table_name,
                    max_points,
                )
            return evicted

    @log_latency()
    def delete_expired(self) -> None:
        try:
            self.evict_expired()
            self.evict_over_capacity()
            logger.info("Successfully swept expired pgvector cache rows.")
        except Exception:
            logger.exception("Failed to delete expired rows from pgvector")

    # ------------------------------------------------------------ health/index
    def ensure_indexes(self) -> None:
        """Verify the migrated table is present.

        Schema and HNSW indexes are owned by the Alembic migration; the
        application role is a non-owner and must not issue DDL.
        """
        try:
            with self._session() as session:
                session.execute(text(f"SELECT 1 FROM {self.table_name} LIMIT 0"))
            logger.info("pgvector cache table '%s' is available", self.table_name)
        except Exception:
            logger.warning(
                "pgvector cache table '%s' is not available; cache will fail "
                "open until the pgvector migration is applied",
                self.table_name,
                exc_info=True,
            )

    def ping(self) -> bool:
        try:
            with self._session() as session:
                session.execute(text(f"SELECT 1 FROM {self.table_name} LIMIT 0"))
            return True
        except Exception as e:
            logger.error("Health check failed for Vector DB (pgvector): %s", e)
            return False

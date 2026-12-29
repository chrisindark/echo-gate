"""Backend-neutral vector-cache port and filter primitives.

The serving path and the admin cache controller must not build Qdrant-specific
``Filter`` / ``Prefetch`` / ``PointStruct`` objects: a second vector-cache
backend (pgvector, ADR 0004) has to plug into the same call sites. This module
holds the narrow port both backends implement and the small filter AST the
router builds, which each backend translates to its own query language.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class CacheFieldMatch:
    """Equality condition on one payload field."""

    key: str
    value: Any


@dataclass(frozen=True)
class CacheFieldRange:
    """Range condition on one numeric payload field (unset bounds are ignored)."""

    key: str
    lt: float | int | None = None
    lte: float | int | None = None
    gt: float | int | None = None
    gte: float | int | None = None


@dataclass(frozen=True)
class CacheFieldEmpty:
    """Condition matching rows where a payload field is absent/empty."""

    key: str


@dataclass(frozen=True)
class CacheFilter:
    """Conjunction of ``must`` conditions and disjunction of ``should`` groups.

    Nested :class:`CacheFilter` entries inside ``should`` model Qdrant's grouped
    OR clauses, e.g. ``scope == TARGET AND tenant_id == T``.
    """

    must: tuple[Any, ...] = field(default_factory=tuple)
    should: tuple[Any, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not isinstance(self.must, tuple):
            object.__setattr__(self, "must", tuple(self.must))
        if not isinstance(self.should, tuple):
            object.__setattr__(self, "should", tuple(self.should))


CacheCondition = CacheFieldMatch | CacheFieldRange | CacheFieldEmpty | CacheFilter


def build_cache_filter(
    filter_payload: dict[str, Any] | None,
) -> CacheFilter | None:
    """Translate ``{field: value}`` / ``{field: {"gte": n}}`` into a filter."""
    if not filter_payload:
        return None
    conditions: list[Any] = []
    for key, value in filter_payload.items():
        if isinstance(value, dict):
            conditions.append(CacheFieldRange(key=key, **value))
        else:
            conditions.append(CacheFieldMatch(key=key, value=value))
    return CacheFilter(must=tuple(conditions))


@runtime_checkable
class CacheBackendPort(Protocol):
    """Narrow vector-cache interface shared by Qdrant and pgvector backends."""

    backend_name: str
    supports_hybrid: bool
    dense_high_threshold: float
    semantic_candidate_threshold: float
    search_limit: int

    def search_exact(
        self, exact_hash: str, tenant_id: str | None = None
    ) -> tuple[dict[str, Any] | None, str | None]: ...

    def search_by_exact_hash(
        self,
        exact_hash: str,
        filter_payload: dict[str, Any] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...

    def query_points_dense(
        self,
        vector: list[float] | None = None,
        using: str | None = None,
        filter_payload: dict[str, Any] | None = None,
        query_filter: CacheFilter | None = None,
        limit: int = 10,
        score_threshold: float | None = None,
    ) -> list[dict[str, Any]]: ...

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
    ) -> list[dict[str, Any]]: ...

    def upsert(self, **kwargs: Any) -> str | None: ...

    def record_hit(self, point_id: str) -> bool: ...

    def delete_point(self, point_id: str) -> bool: ...

    def purge_tenant(self, **kwargs: Any) -> dict[str, Any]: ...

    def list_tenant_ids(self, *, prefix: str = "org_") -> set[str]: ...

    def bulk_evict(self, **kwargs: Any) -> dict[str, Any]: ...

    def delete_expired(self) -> None: ...

    def ensure_indexes(self) -> None: ...

    async def ensure_indexes_async(self) -> None: ...

    async def aclose(self) -> None: ...

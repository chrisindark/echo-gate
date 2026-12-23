"""Storage/broker construction seam.

The cloud needs managed-service connection parameters (TLS, IAM auth,
retry policy) for Redis and the vector cache; self-hosters use plain URLs.
This module centralizes the constructors behind ``StorageFactory`` so a cloud
overlay can inject managed-service clients without forking call sites.

OSS defaults preserve current behavior exactly: ``RedisService()`` from
``config.REDIS_URL``, Qdrant from ``config.QDRANT_URL`` (default), or pgvector
against the primary Postgres when ``CACHE_BACKEND=pgvector`` (ADR 0004).
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.core.config import config
from app.modules.pgvector.llm_cache_pgvector_service import (
    PgVectorCacheCollectionService,
)
from app.modules.qdrant.llm_cache_collection_service import LlmCacheCollectionService
from app.modules.qdrant.qdrant_client_service import QdrantClientService
from app.modules.redis.redis_service import RedisService


class StorageFactory:
    """Builds Redis and vector-cache clients from config (OSS defaults)."""

    @staticmethod
    def redis(url: str | None = None) -> RedisService:
        return RedisService(redis_url=url or config.REDIS_URL)

    @staticmethod
    def qdrant(
        url: str | None = None, api_key: str | None = None
    ) -> QdrantClientService:
        return QdrantClientService(url=url or config.QDRANT_URL, api_key=api_key)

    @staticmethod
    def pgvector(
        session_factory: Callable[[], Session] | None = None,
        vector_size: int | None = None,
    ) -> PgVectorCacheCollectionService:
        return PgVectorCacheCollectionService(
            session_factory=session_factory,
            vector_size=vector_size or config.INFERENCE_EMBEDDING_DIM,
        )

    @classmethod
    def cache_backend(
        cls,
        backend: str | None = None,
        *,
        session_factory: Callable[[], Session] | None = None,
        collection_name: str | None = None,
        vector_size: int | None = None,
    ):
        """Build the vector-cache backend selected by ``CACHE_BACKEND``."""
        selected = (backend or config.CACHE_BACKEND or "qdrant").strip().lower()
        if selected == "pgvector":
            return cls.pgvector(
                session_factory=session_factory, vector_size=vector_size
            )
        return LlmCacheCollectionService(
            client_service=cls.qdrant(),
            collection_name=collection_name or config.QDRANT_COLLECTION_NAME,
            vector_size=vector_size or config.INFERENCE_EMBEDDING_DIM,
        )


def default_factory() -> StorageFactory:
    """The factory the OSS gateway uses (a cloud overlay overrides this)."""
    return StorageFactory()

"""Backend selection, layer gating, and StorageFactory tests (ADR 0004)."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from app.core.config import config
from app.core.storage import StorageFactory
from app.modules.pgvector.llm_cache_pgvector_service import (
    PgVectorCacheCollectionService,
)
from app.modules.qdrant.llm_cache_collection_service import LlmCacheCollectionService

_ENV_KEYS = (
    "CACHE_BACKEND",
    "CACHE_MODE",
    "PGVECTOR_ENABLED",
    "USE_PGVECTOR_EXACT_MATCHING",
    "USE_PGVECTOR_SEMANTIC_MATCHING",
    "QDRANT_ENABLED",
    "USE_QDRANT_EXACT_MATCHING",
    "USE_QDRANT_SEMANTIC_MATCHING",
    "QDRANT_DENSE_SEARCH_HIGH_THRESHOLD",
    "QDRANT_SPARSE_SEARCH_HIGH_THRESHOLD",
    "PGVECTOR_DENSE_SEARCH_HIGH_THRESHOLD",
    "PGVECTOR_SEMANTIC_MIN_SCORE",
    "DATABASE_URL",
)


class _FakeQdrantClientService:
    def collection_exists(self, collection_name: str) -> bool:
        return False

    def create_collection(self, **kwargs) -> bool:
        return True


class TestCacheBackendConfig(unittest.TestCase):
    def setUp(self):
        self._backup = {key: os.environ.get(key) for key in _ENV_KEYS}
        for key in _ENV_KEYS:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self._backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        config.load()

    @staticmethod
    def _load_env(**overrides: str) -> None:
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        os.environ["DATABASE_URL"] = "postgresql+psycopg://app:app@localhost/echo_gate"
        for key, value in overrides.items():
            os.environ[key] = value
        config.load()

    def test_default_backend_is_qdrant(self):
        self._load_env(
            CACHE_MODE="active",
            USE_QDRANT_SEMANTIC_MATCHING="true",
        )
        self.assertEqual(config.CACHE_BACKEND, "qdrant")
        self.assertTrue(config.qdrant_cache_enabled)
        self.assertTrue(config.vector_cache_enabled)
        self.assertFalse(config.pgvector_cache_enabled)
        self.assertTrue(config.cache_layer_enabled("qdrant_semantic"))

    def test_unknown_backend_falls_back_to_qdrant(self):
        self._load_env(CACHE_BACKEND="milvus")
        self.assertEqual(config.CACHE_BACKEND, "qdrant")

    def test_pgvector_backend_is_selected_and_qdrant_is_disabled(self):
        self._load_env(
            CACHE_BACKEND="pgvector",
            CACHE_MODE="active",
            QDRANT_ENABLED="true",
            USE_QDRANT_SEMANTIC_MATCHING="true",
            USE_PGVECTOR_SEMANTIC_MATCHING="true",
            QDRANT_DENSE_SEARCH_HIGH_THRESHOLD="0.99",
            QDRANT_SPARSE_SEARCH_HIGH_THRESHOLD="0.33",
            PGVECTOR_DENSE_SEARCH_HIGH_THRESHOLD="0.91",
            PGVECTOR_SEMANTIC_MIN_SCORE="0.42",
        )
        self.assertEqual(config.CACHE_BACKEND, "pgvector")
        self.assertFalse(config.qdrant_cache_enabled)
        self.assertTrue(config.pgvector_cache_enabled)
        self.assertTrue(config.vector_cache_enabled)
        self.assertTrue(config.cache_layer_enabled("qdrant_semantic"))
        self.assertFalse(config.cache_layer_enabled("qdrant_exact"))
        self.assertEqual(config.PGVECTOR_DENSE_SEARCH_HIGH_THRESHOLD, 0.91)
        self.assertEqual(config.PGVECTOR_SEMANTIC_MIN_SCORE, 0.42)
        self.assertEqual(config.QDRANT_DENSE_SEARCH_HIGH_THRESHOLD, 0.99)

    def test_pgvector_inherits_legacy_flags_when_specific_flags_unset(self):
        self._load_env(
            CACHE_BACKEND="pgvector",
            CACHE_MODE="active",
            USE_QDRANT_SEMANTIC_MATCHING="true",
        )
        self.assertTrue(config.pgvector_cache_enabled)
        self.assertTrue(config.cache_layer_enabled("qdrant_semantic"))

        self._load_env(
            CACHE_BACKEND="pgvector",
            CACHE_MODE="active",
            USE_QDRANT_SEMANTIC_MATCHING="true",
            USE_PGVECTOR_SEMANTIC_MATCHING="false",
        )
        self.assertFalse(config.pgvector_cache_enabled)
        self.assertFalse(config.cache_layer_enabled("qdrant_semantic"))

    def test_pgvector_layer_never_serves_in_shadow_mode(self):
        self._load_env(
            CACHE_BACKEND="pgvector",
            CACHE_MODE="shadow",
            USE_PGVECTOR_SEMANTIC_MATCHING="true",
        )
        self.assertTrue(config.pgvector_cache_enabled)
        self.assertFalse(config.cache_layer_enabled("qdrant_semantic"))


class TestStorageFactoryCacheBackend(unittest.TestCase):
    def test_pgvector_backend_builds_pgvector_service_without_qdrant(self):
        with patch.object(
            StorageFactory,
            "qdrant",
            side_effect=AssertionError("qdrant must not be constructed"),
        ):
            backend = StorageFactory.cache_backend(backend="pgvector", vector_size=3)
        self.assertIsInstance(backend, PgVectorCacheCollectionService)
        self.assertEqual(backend.backend_name, "pgvector")
        self.assertFalse(backend.supports_hybrid)
        self.assertEqual(backend.vector_size, 3)

    def test_qdrant_backend_builds_qdrant_service(self):
        with patch.object(
            StorageFactory, "qdrant", return_value=_FakeQdrantClientService()
        ) as qdrant_factory:
            backend = StorageFactory.cache_backend(
                backend="qdrant", collection_name="test_collection", vector_size=3
            )
        qdrant_factory.assert_called_once()
        self.assertIsInstance(backend, LlmCacheCollectionService)
        self.assertEqual(backend.backend_name, "qdrant")
        self.assertTrue(backend.supports_hybrid)


if __name__ == "__main__":
    unittest.main()

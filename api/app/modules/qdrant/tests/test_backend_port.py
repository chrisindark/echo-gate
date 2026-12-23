"""Qdrant backend accepts the backend-neutral filter AST."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from qdrant_client.http import models

from app.core.cache_backend import (
    CacheFieldEmpty,
    CacheFieldMatch,
    CacheFieldRange,
    CacheFilter,
)
from app.modules.qdrant.llm_cache_collection_service import (
    LlmCacheCollectionService,
    _to_qdrant_filter,
)


class TestQdrantFilterTranslation(unittest.TestCase):
    def test_translates_nested_scope_filter(self):
        neutral = CacheFilter(
            must=(
                CacheFieldMatch(key="model", value="gpt-4o-mini"),
                CacheFieldRange(key="expires_at", gte=100),
                CacheFieldEmpty(key="stop_hash"),
            ),
            should=(
                CacheFieldMatch(key="scope", value="GLOBAL"),
                CacheFilter(
                    must=(
                        CacheFieldMatch(key="scope", value="TENANT"),
                        CacheFieldMatch(key="tenant_id", value="acme"),
                    )
                ),
            ),
        )
        translated = _to_qdrant_filter(neutral)

        self.assertIsInstance(translated, models.Filter)
        self.assertEqual(len(translated.must), 3)
        self.assertEqual(translated.must[0].key, "model")
        self.assertEqual(translated.must[0].match.value, "gpt-4o-mini")
        self.assertEqual(translated.must[1].range.gte, 100)
        self.assertEqual(translated.must[2].is_empty.key, "stop_hash")
        self.assertEqual(len(translated.should), 2)
        self.assertIsInstance(translated.should[1], models.Filter)
        self.assertEqual(translated.should[1].must[1].match.value, "acme")

    def test_passthrough_and_none(self):
        original = models.Filter(must=[])
        self.assertIs(_to_qdrant_filter(original), original)
        self.assertIsNone(_to_qdrant_filter(None))


class _FakeClientService:
    def __init__(self):
        self.query_kwargs = None

    def collection_exists(self, collection_name):
        return False

    def create_collection(self, **kwargs):
        return True

    def query_points(self, **kwargs):
        self.query_kwargs = kwargs
        return SimpleNamespace(
            points=[SimpleNamespace(payload={"prompt": "hi"}, score=0.9, id="p1")]
        )


class TestQdrantQueryUsesNeutralFilter(unittest.TestCase):
    def test_dense_query_translates_filter_before_client_call(self):
        client = _FakeClientService()
        service = LlmCacheCollectionService(client_service=client)
        matches = service.query_points_dense(
            vector=[0.1, 0.2],
            using="prompt_embedding",
            query_filter=CacheFilter(
                must=(CacheFieldMatch(key="model", value="gpt-4o-mini"),)
            ),
            limit=1,
        )

        self.assertEqual(matches[0]["id"], "p1")
        passed = client.query_kwargs["query_filter"]
        self.assertIsInstance(passed, models.Filter)
        self.assertEqual(passed.must[0].match.value, "gpt-4o-mini")


if __name__ == "__main__":
    unittest.main()

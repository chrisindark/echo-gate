"""Router consumes backend-specific thresholds through the cache port."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.core.config import config
from app.modules.chat.chat_schema import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
)
from app.modules.llm.llm_router_service import (
    LlmRouterService,
    _backend_numeric_attr,
)


class _StubEmbeddingService:
    model_name = "BAAI/bge-small-en-v1.5"

    async def get_embedding_async(self, text: str) -> list[float]:
        return [0.1] * 384

    def get_sparse_embedding(self, text: str):
        return {"indices": [], "values": []}


class _StubCache:
    dense_high_threshold = 0.5
    semantic_candidate_threshold = 0.9

    def __init__(self, dense_matches=None, semantic_matches=None):
        self.dense_matches = dense_matches or []
        self.semantic_matches = semantic_matches or []
        self.reranker_called = False

    def query_points_dense(self, **kwargs):
        return self.dense_matches

    def query_points_rrf(self, **kwargs):
        return self.semantic_matches


def _response() -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id="resp",
        created=1,
        model="gpt-4o-mini",
        choices=[
            Choice(index=0, message=ChatMessage(role="assistant", content="answer"))
        ],
    )


def _request() -> ChatCompletionRequest:
    return ChatCompletionRequest(
        service_name="openai",
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="What is Echo Gate?")],
    )


def _router(cache) -> LlmRouterService:
    return LlmRouterService(
        llm_provider_service=MagicMock(),
        embedding_service=_StubEmbeddingService(),
        llm_cache_service=cache,
        redis_service=MagicMock(),
        reranker_service=MagicMock(),
        intent_classifier_service=MagicMock(),
        entity_extractor_service=MagicMock(),
        llm_usage_service=MagicMock(),
    )


class TestBackendNumericAttr(unittest.TestCase):
    def test_reads_numeric_attribute_and_ignores_mock(self):
        class Backend:
            dense_high_threshold = 0.73

        self.assertEqual(
            _backend_numeric_attr(Backend(), "dense_high_threshold", 0.98), 0.73
        )
        self.assertEqual(
            _backend_numeric_attr(MagicMock(), "dense_high_threshold", 0.98), 0.98
        )
        self.assertEqual(_backend_numeric_attr(None, "missing", 0.5), 0.5)


class TestRouterUsesBackendThresholds(unittest.IsolatedAsyncioTestCase):
    async def test_dense_fast_path_uses_backend_threshold_over_qdrant_knob(self):
        cached = _response()
        cache = _StubCache(
            dense_matches=[
                {
                    "id": "fast-1",
                    "score": 0.6,
                    "payload": {
                        "prompt": "What is Echo Gate?",
                        "response": cached.model_dump(),
                        "expires_at": 9_999_999_999,
                    },
                }
            ]
        )
        router = _router(cache)
        with (
            patch.object(config, "cache_layer_enabled", return_value=True),
            patch.object(config, "QDRANT_DENSE_SEARCH_HIGH_THRESHOLD", 0.99),
        ):
            result = await router.evaluate_semantic_cache(_request(), force=True)

        self.assertIsNotNone(result["response"])
        self.assertEqual(result["cache_info"]["point_id"], "fast-1")
        self.assertEqual(result["cache_info"]["source"], "qdrant_fast_path")

    async def test_semantic_candidate_floor_uses_backend_threshold(self):
        cache = _StubCache(
            dense_matches=[],
            semantic_matches=[
                {
                    "id": "sem-1",
                    "score": 0.5,
                    "payload": {
                        "prompt": "What is Echo Gate?",
                        "response": _response().model_dump(),
                    },
                }
            ],
        )
        router = _router(cache)
        with (
            patch.object(config, "cache_layer_enabled", return_value=True),
            patch.object(config, "QDRANT_SPARSE_SEARCH_HIGH_THRESHOLD", 0.1),
        ):
            result = await router.evaluate_semantic_cache(_request(), force=True)

        self.assertIsNone(result["response"])
        self.assertEqual(result["eligible_matches"], [])
        router.reranker_service.rerank.assert_not_called()


if __name__ == "__main__":
    unittest.main()

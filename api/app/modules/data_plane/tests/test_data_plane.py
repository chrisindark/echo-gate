"""Contract tests for the public embeddings and rerank data-plane surfaces.

Pins the SDK-facing shapes, quota + trace + usage recording, and the distinction
from cache lookups: an inference outage is a structured 503, never fail-open.
"""

from __future__ import annotations

import base64
import struct
import unittest
from unittest.mock import AsyncMock, MagicMock

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.core.dependencies import (
    get_gateway_requests_service,
    get_inference_client,
    get_llm_quota_service,
    get_llm_usage_service,
)
from app.core.error_envelopes import (
    install_error_envelopes,
    surface_for_path,
)
from app.core.middlewares import TenantContextMiddleware, UserMiddleware
from app.modules.data_plane.data_plane_controller import data_plane_router
from app.modules.inference.inference_client import (
    InferenceClient,
    InferenceRequestError,
    InferenceUnavailable,
)
from app.modules.llm_quota.llm_quota_service import QuotaStatus

EMBED_MODEL = "BAAI/bge-small-en-v1.5"
RERANK_MODEL = "Alibaba-NLP/gte-reranker-modernbert-base"


class _FakeInference:
    enabled = True

    def __init__(self, *, embed_error=None, rerank_error=None):
        self.embed_error = embed_error
        self.rerank_error = rerank_error
        self.embed_calls: list[dict] = []
        self.rerank_calls: list[dict] = []

    async def embed_response(self, texts, *, model=None, dimensions=None):
        self.embed_calls.append(
            {"texts": list(texts), "model": model, "dimensions": dimensions}
        )
        if self.embed_error:
            raise self.embed_error
        vectors = [[0.25, -0.5] for _ in texts]
        dim = dimensions or 2
        return {
            "object": "list",
            "model": EMBED_MODEL,
            "data": [
                {"object": "embedding", "index": i, "embedding": v[:dim]}
                for i, v in enumerate(vectors)
            ],
            "usage": {"prompt_tokens": len(texts) * 3, "total_tokens": len(texts) * 3},
        }

    async def rerank_response(
        self,
        query,
        documents,
        *,
        model=None,
        top_n=None,
        return_documents=False,
    ):
        self.rerank_calls.append(
            {
                "query": query,
                "documents": list(documents),
                "model": model,
                "top_n": top_n,
                "return_documents": return_documents,
            }
        )
        if self.rerank_error:
            raise self.rerank_error
        scored = [
            {
                "index": index,
                "score": 0.9 if index == 0 else 0.1,
                "score_raw": 2.2 if index == 0 else -2.2,
            }
            for index in range(len(documents))
        ]
        scored.sort(key=lambda item: item["score"], reverse=True)
        if top_n is not None:
            scored = scored[:top_n]
        if return_documents:
            for item in scored:
                item["document"] = {"text": documents[item["index"]]}
        return {
            "results": scored,
            "meta": {
                "model": RERANK_MODEL,
                "billed_units": {"documents": len(documents)},
            },
        }


class _LegacyEmbedInference:
    """A test double implementing only the pre-existing cache-facing methods."""

    enabled = True

    def __init__(self):
        self.embed_calls = 0
        self.rerank_calls = 0

    async def embed(self, texts, *, model=None):
        self.embed_calls += 1
        return [[1.0, 2.0] for _ in texts]

    async def rerank(self, query, documents, *, role="rerank", model=None):
        self.rerank_calls += 1
        return [2.2 if index == 0 else -2.2 for index in range(len(documents))]


class _FakeQuota:
    def __init__(self):
        self.check_calls: list[dict] = []
        self.record_tokens = AsyncMock()

    async def check_quota(self, **kwargs):
        self.check_calls.append(kwargs)
        return QuotaStatus(
            limit_requests=10,
            remaining_requests=9,
            reset_requests_seconds=60,
            limit_tokens=20000,
            remaining_tokens=19000,
            reset_tokens_seconds=60,
        )


def _build_client(inference, quota):
    app = FastAPI()
    install_error_envelopes(app)
    app.add_middleware(UserMiddleware)
    app.add_middleware(TenantContextMiddleware)
    app.include_router(data_plane_router)

    trace_service = MagicMock()
    trace_service.log_request.return_value = MagicMock(id=1)
    usage_service = MagicMock()
    usage_service.create_llm_usage_log.return_value = MagicMock(id=1)

    app.dependency_overrides[get_inference_client] = lambda: inference
    app.dependency_overrides[get_llm_quota_service] = lambda: quota
    app.dependency_overrides[get_gateway_requests_service] = lambda: trace_service
    app.dependency_overrides[get_llm_usage_service] = lambda: usage_service
    return TestClient(app, raise_server_exceptions=False), trace_service, usage_service


class TestEmbeddingsSurface(unittest.TestCase):
    def test_openai_client_shape_records_quota_trace_and_usage(self):
        inference = _FakeInference()
        quota = _FakeQuota()
        client, trace, usage = _build_client(inference, quota)

        response = client.post(
            "/v1/embeddings",
            json={
                "model": "text-embedding-3-small",
                "input": ["alpha", "beta"],
                "metadata": {"feature": "rag"},
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["object"], "list")
        self.assertEqual(body["model"], EMBED_MODEL)
        self.assertEqual(len(body["data"]), 2)
        self.assertEqual(body["data"][0]["object"], "embedding")
        self.assertEqual(body["data"][0]["index"], 0)
        self.assertEqual(body["data"][0]["embedding"], [0.25, -0.5])
        self.assertEqual(body["usage"], {"prompt_tokens": 6, "total_tokens": 6})
        self.assertEqual(inference.embed_calls[0]["texts"], ["alpha", "beta"])

        # The quota guard applied the inference provider scope and counted RPM.
        self.assertEqual(quota.check_calls[0]["provider"], "inference")
        self.assertEqual(quota.check_calls[0]["model"], "text-embedding-3-small")
        # TPM is recorded against the same bucket/model the guard checked.
        quota.record_tokens.assert_awaited_once()
        record_kwargs = quota.record_tokens.await_args.kwargs
        self.assertEqual(record_kwargs["provider"], "inference")
        self.assertEqual(record_kwargs["model"], "text-embedding-3-small")
        self.assertEqual(record_kwargs["total_tokens"], 6)

        trace.log_request.assert_called_once()
        trace_data = trace.log_request.call_args.args[0]
        self.assertEqual(trace_data.routing_decision.value, "EMBEDDINGS")
        self.assertEqual(trace_data.provider, "inference")
        self.assertEqual(trace_data.model, EMBED_MODEL)
        self.assertEqual(trace_data.query_text, '["alpha", "beta"]')
        self.assertEqual(trace_data.metadata_, {"feature": "rag"})

        usage.create_llm_usage_log.assert_called_once()
        usage_data = usage.create_llm_usage_log.call_args.args[0]
        self.assertEqual(usage_data.service_name, "inference")
        self.assertEqual(usage_data.model, EMBED_MODEL)
        self.assertEqual(usage_data.total_tokens, 6)
        self.assertEqual(usage_data.metadata_, {"feature": "rag"})
        self.assertEqual(usage_data.extra_metadata["capability"], "embeddings")

    def test_single_string_input_and_base64_encoding(self):
        inference = _FakeInference()
        client, *_ = _build_client(inference, _FakeQuota())

        response = client.post(
            "/v1/embeddings",
            json={
                "model": "text-embedding-3-small",
                "input": "hello",
                "encoding_format": "base64",
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        encoded = response.json()["data"][0]["embedding"]
        self.assertIsInstance(encoded, str)
        decoded = list(struct.unpack("<2f", base64.b64decode(encoded)))
        self.assertAlmostEqual(decoded[0], 0.25)
        self.assertAlmostEqual(decoded[1], -0.5)

    def test_inference_outage_is_structured_503_not_fail_open(self):
        inference = _FakeInference(
            embed_error=InferenceUnavailable("connection refused")
        )
        quota = _FakeQuota()
        client, trace, _usage = _build_client(inference, quota)

        response = client.post(
            "/v1/embeddings",
            json={"model": "text-embedding-3-small", "input": "hello"},
        )

        self.assertEqual(response.status_code, 503)
        error = response.json()["error"]
        self.assertEqual(error["type"], "server_error")
        self.assertEqual(error["code"], "inference_unavailable")
        self.assertIn("unavailable", error["message"].lower())
        self.assertEqual(
            response.headers["x-echogate-error-code"], "inference_unavailable"
        )
        self.assertEqual(response.headers["x-gateway-degradation"], "hard_down")
        self.assertIn("retry-after", response.headers)
        quota.record_tokens.assert_not_awaited()
        trace_data = trace.log_request.call_args.args[0]
        self.assertEqual(trace_data.routing_decision.value, "EMBEDDINGS")
        self.assertIn("connection refused", trace_data.error_message)

    def test_inference_rejection_maps_to_400(self):
        inference = _FakeInference(embed_error=InferenceRequestError("unknown model"))
        client, *_ = _build_client(inference, _FakeQuota())

        response = client.post(
            "/v1/embeddings",
            json={"model": "not-a-model", "input": "hello"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "inference_invalid_request")

    def test_legacy_embed_stub_is_supported(self):
        inference = _LegacyEmbedInference()
        client, *_ = _build_client(inference, _FakeQuota())

        response = client.post(
            "/api/v1/embeddings",
            json={"model": "embed", "input": "hello"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(resp_embedding(response), [1.0, 2.0])
        self.assertEqual(inference.embed_calls, 1)

    def test_surface_detection_includes_data_plane(self):
        self.assertEqual(surface_for_path("/v1/embeddings"), "openai")
        self.assertEqual(surface_for_path("/v1/rerank"), "openai")


def resp_embedding(response):
    return response.json()["data"][0]["embedding"]


class TestRerankSurface(unittest.TestCase):
    def test_cohere_jina_shape_preserves_order_and_records_accounting(self):
        inference = _FakeInference()
        quota = _FakeQuota()
        client, trace, usage = _build_client(inference, quota)

        response = client.post(
            "/v1/rerank",
            json={
                "model": "rerank-english-v3.0",
                "query": "capital of France",
                "documents": ["Paris is the capital.", "Bananas are yellow."],
                "return_documents": True,
                "metadata": {"feature": "search"},
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["id"].startswith("rerank-"))
        self.assertEqual(body["model"], RERANK_MODEL)
        self.assertEqual(len(body["results"]), 2)
        first = body["results"][0]
        self.assertEqual(first["index"], 0)
        self.assertAlmostEqual(first["relevance_score"], 0.9)
        self.assertAlmostEqual(first["score"], 0.9)
        self.assertAlmostEqual(first["score_raw"], 2.2)
        self.assertEqual(first["document"], {"text": "Paris is the capital."})
        self.assertEqual(body["meta"]["billed_units"]["documents"], 2)
        self.assertEqual(body["meta"]["model"], RERANK_MODEL)
        self.assertGreater(body["usage"]["total_tokens"], 0)
        self.assertEqual(inference.rerank_calls[0]["query"], "capital of France")

        self.assertEqual(quota.check_calls[0]["provider"], "inference")
        self.assertEqual(quota.check_calls[0]["model"], "rerank-english-v3.0")
        quota.record_tokens.assert_awaited_once()
        self.assertEqual(quota.record_tokens.await_args.kwargs["provider"], "inference")
        trace_data = trace.log_request.call_args.args[0]
        self.assertEqual(trace_data.routing_decision.value, "RERANK")
        self.assertEqual(trace_data.query_text, "capital of France")
        usage_data = usage.create_llm_usage_log.call_args.args[0]
        self.assertEqual(usage_data.extra_metadata["capability"], "rerank")
        self.assertEqual(usage_data.metadata_, {"feature": "search"})

    def test_texts_alias_and_top_n(self):
        inference = _FakeInference()
        client, *_ = _build_client(inference, _FakeQuota())

        response = client.post(
            "/v1/rerank",
            json={
                "model": "rerank-v3.5",
                "query": "q",
                "texts": ["one", "two"],
                "top_n": 1,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["results"]), 1)
        self.assertEqual(response.json()["results"][0]["index"], 0)
        self.assertNotIn("document", response.json()["results"][0])

    def test_inference_outage_is_structured_503(self):
        inference = _FakeInference(rerank_error=InferenceUnavailable("engine down"))
        quota = _FakeQuota()
        client, trace, _usage = _build_client(inference, quota)

        response = client.post(
            "/v1/rerank",
            json={"model": "rerank-v3.5", "query": "q", "documents": ["d"]},
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "inference_unavailable")
        self.assertIn("retry-after", response.headers)
        quota.record_tokens.assert_not_awaited()
        self.assertEqual(
            trace.log_request.call_args.args[0].routing_decision.value, "RERANK"
        )

    def test_legacy_rerank_stub_is_supported(self):
        inference = _LegacyEmbedInference()
        client, *_ = _build_client(inference, _FakeQuota())

        response = client.post(
            "/api/v1/rerank",
            json={"model": "rerank", "query": "q", "documents": ["a", "b"]},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertAlmostEqual(
            response.json()["results"][0]["relevance_score"], 0.90025, places=4
        )
        self.assertEqual(inference.rerank_calls, 1)

    def test_empty_documents_validation_uses_openai_envelope(self):
        client, *_ = _build_client(_FakeInference(), _FakeQuota())
        response = client.post(
            "/v1/rerank",
            json={"model": "rerank", "query": "q", "documents": []},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["type"], "invalid_request_error")


class TestInferenceClientRawResponses(unittest.IsolatedAsyncioTestCase):
    async def test_embed_response_preserves_model_usage_and_dimensions(self):
        seen = {}

        def handler(request):
            seen.update(json_loads(request))
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "model": EMBED_MODEL,
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.1]}],
                    "usage": {"prompt_tokens": 2, "total_tokens": 2},
                },
            )

        client = _mock_client(handler)
        body = await client.embed_response(["x"], dimensions=1)
        self.assertEqual(body["model"], EMBED_MODEL)
        self.assertEqual(body["usage"]["total_tokens"], 2)
        self.assertEqual(seen["input"], ["x"])
        self.assertTrue(seen["dense"])
        self.assertEqual(seen["dimensions"], 1)

    async def test_rerank_response_returns_sorted_normalized_results(self):
        def handler(request):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 1, "score": 0.9, "score_raw": 2.2},
                        {"index": 0, "score": 0.1, "score_raw": -2.2},
                    ],
                    "meta": {
                        "model": RERANK_MODEL,
                        "billed_units": {"documents": 2},
                    },
                },
            )

        client = _mock_client(handler)
        body = await client.rerank_response(
            "q", ["a", "b"], top_n=2, return_documents=True
        )
        self.assertEqual(body["results"][0]["index"], 1)
        self.assertEqual(body["meta"]["model"], RERANK_MODEL)


def json_loads(request):
    import json

    return json.loads(request.content)


def _mock_client(handler):
    client = InferenceClient("http://inference.test")
    client.max_retries = 0
    client._async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://inference.test",
        timeout=5.0,
    )
    return client


if __name__ == "__main__":
    unittest.main()

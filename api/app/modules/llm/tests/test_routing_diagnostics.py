"""Routing attempt diagnostics and transient upstream-limit observations."""

from __future__ import annotations

import json
import time
import unittest
from unittest.mock import AsyncMock, MagicMock

import httpx
from fastapi import HTTPException

from app.core.constants import EchoGateHeaders
from app.core.routing_diagnostics import (
    MAX_ROUTING_ATTEMPTS,
    build_routing_diagnostics,
    serialize_routing_diagnostics,
)
from app.modules.chat.chat_schema import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
)
from app.modules.llm.llm_provider_service import LlmProviderService
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.llm.providers.common import (
    http_exception_from_response,
    observed_upstream_limits,
)


def _response() -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id="chatcmpl-test",
        object="chat.completion",
        created=1,
        model="openai/gpt-oss-120b",
        choices=[Choice(index=0, message=ChatMessage(role="assistant", content="hi"))],
    )


class TestUpstreamObservation(unittest.TestCase):
    def test_observation_keeps_retry_after_but_not_fleet_capacity(self):
        response = httpx.Response(
            429,
            headers={
                "Retry-After": "17",
                "X-RateLimit-Limit-Requests": "1000",
                "X-RateLimit-Remaining-Requests": "3",
            },
        )
        observation = observed_upstream_limits(response)

        self.assertEqual(observation["retry_after_seconds"], 17)
        self.assertTrue(observation["rate_limit_headers_present"])
        self.assertTrue(observation["observed_throttle"])
        self.assertNotIn("remaining", json.dumps(observation).lower())
        self.assertNotIn("1000", json.dumps(observation))

    def test_http_exception_carries_observation_without_exposing_counts(self):
        response = httpx.Response(
            429,
            headers={
                "Retry-After": "5",
                "X-RateLimit-Remaining-Requests": "0",
            },
        )
        exc = http_exception_from_response(response, "rate limited")
        self.assertEqual(exc.status_code, 429)
        self.assertEqual(exc.headers, None)
        self.assertEqual(exc.upstream_observation["retry_after_seconds"], 5)
        self.assertNotIn("X-RateLimit", json.dumps(exc.upstream_observation))


class TestRoutingDiagnosticsHelpers(unittest.TestCase):
    def test_bounded_serialization(self):
        attempts = [
            {
                "service": "groq",
                "model": "m",
                "outcome": "error",
                "reason": "provider_rate_limit",
            }
        ] * (MAX_ROUTING_ATTEMPTS + 3)
        diag = build_routing_diagnostics(
            requested_provider="auto",
            requested_model="cheap",
            attempts=attempts,
        )
        self.assertTrue(diag["truncated"])
        self.assertEqual(len(diag["attempts"]), MAX_ROUTING_ATTEMPTS)
        serialized = serialize_routing_diagnostics(diag)
        self.assertIn('"requested_model":"cheap"', serialized)


class TestRouterRoutingAttempts(unittest.IsolatedAsyncioTestCase):
    async def test_alias_fallback_records_observed_upstream_rate_limit(self):
        provider = MagicMock(spec=LlmProviderService)
        rate_limited = http_exception_from_response(
            httpx.Response(
                429,
                headers={
                    "Retry-After": "12",
                    "X-RateLimit-Remaining-Requests": "1",
                },
            ),
            "Groq rate limited",
        )
        provider.generate_groq_completion = AsyncMock(
            side_effect=[rate_limited, _response()]
        )
        provider.generate_google_genai_completion = AsyncMock(return_value=_response())

        router = LlmRouterService(
            llm_provider_service=provider,
            embedding_service=MagicMock(),
            llm_cache_service=MagicMock(),
            redis_service=MagicMock(),
            reranker_service=MagicMock(),
            intent_classifier_service=MagicMock(),
            entity_extractor_service=MagicMock(),
            llm_usage_service=MagicMock(),
        )
        request = ChatCompletionRequest(
            service_name="auto",
            model="cheap",
            messages=[ChatMessage(role="user", content="hello")],
        )

        # First cheap target (groq gpt-oss-120b) returns 429; router falls back to second target.
        resp, service, model = await router._call_provider_with_retry(
            request=request,
            service_name="groq",
            max_retries=0,
            timeout_seconds=5.0,
        )

        self.assertEqual(service, "groq")
        diagnostics = resp._routing_diagnostics
        self.assertEqual(diagnostics["requested_model"], "cheap")
        self.assertEqual(len(diagnostics["attempts"]), 2)
        first, second = diagnostics["attempts"]
        self.assertEqual(first["service"], "groq")
        self.assertEqual(first["outcome"], "error")
        self.assertIn(first["reason"], ("provider_rate_limit", "provider_error"))
        self.assertEqual(first["status_code"], 429)
        self.assertEqual(first["upstream_retry_after_seconds"], 12)
        self.assertTrue(first["upstream_limit_observed"])
        self.assertEqual(second["outcome"], "success")
        self.assertEqual(second["reason"], "ok")
        self.assertEqual(resp._resolved_provider, "groq")
        self.assertEqual(resp._resolved_model, "openai/gpt-oss-120b")

    async def test_all_candidates_failed_exception_carries_attempts_header(self):
        provider = MagicMock(spec=LlmProviderService)
        provider.generate_openrouter_completion = AsyncMock(
            side_effect=HTTPException(status_code=429, detail="rate limited")
        )
        provider.generate_groq_completion = AsyncMock(
            side_effect=HTTPException(status_code=503, detail="unavailable")
        )
        provider.generate_gemini_completion = AsyncMock(
            side_effect=HTTPException(status_code=500, detail="boom")
        )
        provider.generate_openai_completion = AsyncMock(
            side_effect=HTTPException(status_code=502, detail="bad gateway")
        )

        router = LlmRouterService(
            llm_provider_service=provider,
            embedding_service=MagicMock(),
            llm_cache_service=MagicMock(),
            redis_service=MagicMock(),
            reranker_service=MagicMock(),
            intent_classifier_service=MagicMock(),
            entity_extractor_service=MagicMock(),
            llm_usage_service=MagicMock(),
        )
        request = ChatCompletionRequest(
            service_name="auto",
            model="cheap",
            messages=[ChatMessage(role="user", content="hello")],
        )

        with self.assertRaises(HTTPException) as ctx:
            await router._call_provider_with_retry(
                request=request,
                service_name="openrouter",
                max_retries=0,
                timeout_seconds=5.0,
            )

        headers = ctx.exception.headers or {}
        raw = headers[EchoGateHeaders.ROUTE_ATTEMPTS]
        payload = json.loads(raw)
        self.assertEqual(payload["requested_model"], "cheap")
        self.assertGreaterEqual(len(payload["attempts"]), 2)
        self.assertTrue(all(a["outcome"] == "error" for a in payload["attempts"]))
        self.assertNotIn("remaining", raw.lower())

    async def test_circuit_open_candidate_is_reported_as_skipped(self):
        provider = MagicMock(spec=LlmProviderService)
        provider.generate_groq_completion = AsyncMock(
            side_effect=HTTPException(status_code=503, detail="down")
        )
        provider.generate_gemini_completion = AsyncMock(
            side_effect=HTTPException(status_code=503, detail="down")
        )
        provider.generate_openai_completion = AsyncMock(
            side_effect=HTTPException(status_code=503, detail="down")
        )
        provider.generate_openrouter_completion = AsyncMock(
            side_effect=HTTPException(status_code=503, detail="down")
        )
        router = LlmRouterService(
            llm_provider_service=provider,
            embedding_service=MagicMock(),
            llm_cache_service=MagicMock(),
            redis_service=MagicMock(),
            reranker_service=MagicMock(),
            intent_classifier_service=MagicMock(),
            entity_extractor_service=MagicMock(),
            llm_usage_service=MagicMock(),
        )
        request = ChatCompletionRequest(
            service_name="groq",
            model="openai/gpt-oss-20b",
            messages=[ChatMessage(role="user", content="hello")],
        )

        from app.core.circuit_breaker import (
            CircuitBreakerState,
            circuit_breaker_registry,
        )

        breaker = circuit_breaker_registry.get_breaker("groq")
        breaker._state = CircuitBreakerState.OPEN
        breaker._last_failure_time = time.monotonic()
        self.assertFalse(breaker.can_execute())

        with self.assertRaises(HTTPException) as ctx:
            await router._call_provider_with_retry(
                request=request,
                service_name="groq",
                max_retries=0,
                timeout_seconds=5.0,
            )
        raw = (ctx.exception.headers or {})[EchoGateHeaders.ROUTE_ATTEMPTS]
        payload = json.loads(raw)
        self.assertEqual(payload["attempts"][0]["outcome"], "skipped")
        self.assertEqual(payload["attempts"][0]["reason"], "circuit_open")


class TestCompletionHeadersRouting(unittest.TestCase):
    def test_completion_headers_emit_route_and_resolved_target(self):
        from app.core.completion_headers import completion_headers

        resp = _response()
        resp._routing_diagnostics = build_routing_diagnostics(
            requested_provider="auto",
            requested_model="cheap",
            attempts=[
                {
                    "service": "groq",
                    "model": "openai/gpt-oss-120b",
                    "outcome": "success",
                    "reason": "ok",
                }
            ],
        )
        resp._resolved_provider = "groq"
        resp._resolved_model = "openai/gpt-oss-120b"

        request = ChatCompletionRequest(
            service_name="auto",
            model="cheap",
            messages=[ChatMessage(role="user", content="hello")],
        )
        headers = completion_headers(request=request, response=resp)
        self.assertEqual(headers[EchoGateHeaders.PROVIDER_RESOLVED], "groq")
        self.assertEqual(headers[EchoGateHeaders.MODEL_RESOLVED], "openai/gpt-oss-120b")
        payload = json.loads(headers[EchoGateHeaders.ROUTE_ATTEMPTS])
        self.assertEqual(payload["attempts"][0]["reason"], "ok")
        self.assertLess(time.time(), 10**12)


if __name__ == "__main__":
    unittest.main()

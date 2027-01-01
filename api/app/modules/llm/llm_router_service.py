from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import random
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Coroutine
from typing import Any

from fastapi import HTTPException

from app.core.bulkhead import BulkheadLimitExceededException, bulkhead_manager
from app.core.cache_backend import (
    CacheFieldEmpty,
    CacheFieldMatch,
    CacheFieldRange,
    CacheFilter,
)
from app.core.circuit_breaker import (
    CircuitBreakerOpenException,
    circuit_breaker_registry,
)
from app.core.completion_headers import is_cache_hit
from app.core.config import config
from app.core.constants import (
    CACHE_KEY_VERSION,
    CACHE_NEGATIVE_TTL_OFFSET,
    CALLER_SERVICE_NAME,
    EMBEDDING_DOCUMENT_PREFIX,
    EMBEDDING_QUERY_PREFIX,
    EMBEDDING_VERSION,
    INTENT_PROMPT_VERSION,
    JUDGE_PROMPT_VERSION,
    MOCK_RESPONSE_TEXT,
    PROMPT_VERSION,
    RERANKER_VERSION,
    SCOPE_HIERARCHY,
    SPARSE_EMBEDDING_VERSION,
)
from app.core.degradation import (
    cache_degradation_scope,
    mark_cache_degraded,
    resolve_degradation_state,
)
from app.core.error_classification import classify_provider_error
from app.core.events import (
    emit_audit_failed,
    emit_byok_credential_used,
    emit_cache_miss,
    emit_provider_failure,
)
from app.core.logger import correlation_id_ctx_var, log_latency
from app.core.metrics import (
    estimated_provider_latency_seconds,
    record_cache_lookup,
    record_cache_savings,
    record_provider_latency,
)
from app.core.pricing import calculate_cost, get_model_price_info
from app.core.prompt_identity import (
    PROMPT_MODEL_PREFIX,
    PROMPT_SEGMENT_SEPARATOR,
    compute_prompt_hash,
)
from app.core.retry import execute_with_retry
from app.core.rls import ANONYMOUS_TENANT
from app.core.routing_diagnostics import (
    attach_routing_diagnostics,
    build_routing_diagnostics,
    make_attempt,
)
from app.core.telemetry import (
    ECHOGATE_CACHE_HIT,
    ECHOGATE_CONVERSATION_ID,
    ECHOGATE_DEGRADATION_STATE,
    ECHOGATE_EXACT_HASH,
    ECHOGATE_SESSION_ID,
    ECHOGATE_TENANT_ID,
    ECHOGATE_USER_ID,
    GEN_AI_REQUEST_MAX_TOKENS,
    GEN_AI_REQUEST_MODEL,
    GEN_AI_REQUEST_TEMPERATURE,
    GEN_AI_REQUEST_TOP_P,
    GEN_AI_SYSTEM,
    GEN_AI_USAGE_COMPLETION_TOKENS,
    GEN_AI_USAGE_PROMPT_TOKENS,
    GEN_AI_USAGE_TOTAL_TOKENS,
    SPAN_CACHE_QDRANT_EXACT,
    SPAN_CACHE_REDIS,
    SPAN_GENERATE_COMPLETION,
    SPAN_GENERATE_STREAM,
    SPAN_PROVIDER_CALL,
    correlation_trace_id,
    trace_span,
)

try:
    from app.modules.cache_audit.cache_audit_schema import CacheAuditCreate
    from app.modules.cache_audit.cache_audit_service import CacheAuditService
except Exception:  # pragma: no cover - lightweight deployments
    CacheAuditCreate = None
    CacheAuditService = None
from app.modules.chat.chat_schema import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    StreamAccumulator,
    content_parts_digest,
    response_to_stream_chunks_natural,
)

try:
    from app.modules.embedding.embedding_service import EmbeddingService
except Exception:  # pragma: no cover - lightweight deployments
    EmbeddingService = None
from app.modules.gateway_requests.gateway_requests_schema import (
    EvaluationStatus,
    GatewayRequestLogCreate,
    RoutingDecision,
)
from app.modules.gateway_requests.gateway_requests_service import GatewayRequestsService

try:
    from app.modules.inference.inference_client import InferenceUnavailable
except Exception:  # pragma: no cover - lightweight deployments
    InferenceUnavailable = Exception
try:
    from app.modules.intent_classifier.entity_extractor_service import (
        EntityExtractorService,
    )
    from app.modules.intent_classifier.intent_classifier_service import (
        IntentClassifierService,
    )
    from app.modules.intent_classifier.intent_schema import IntentEnum
except Exception:  # pragma: no cover - lightweight deployments
    EntityExtractorService = None
    IntentClassifierService = None
    IntentEnum = None
from app.modules.guardrails.guardrails_schema import GuardrailEvaluationResult
from app.modules.guardrails.guardrails_service import (
    GuardrailBlockedError,
    GuardrailsService,
)
from app.modules.llm.cache_confidence import CacheConfidenceEvaluator
from app.modules.llm.llm_provider_service import LlmProviderService
from app.modules.llm.model_registry import ModelTarget, model_registry
from app.modules.llm_quota.llm_quota_service import LlmQuotaService
from app.modules.llm_usage.llm_usage_schema import LlmUsageLogCreate
from app.modules.llm_usage.llm_usage_service import LlmUsageService
from app.modules.pii_scrubber.pii_scrubber_service import PiiScrubberService
from app.modules.prompt_optimization.prompt_optimizer import PromptOptimizer
from app.modules.provider_credentials.provider_credentials_service import (
    ProviderCredentialError,
    ResolvedProviderCredential,
    normalize_provider,
)
from app.modules.tenant_policy.tenant_policy_service import TenantPolicyService

try:
    from app.modules.qdrant.llm_cache_collection_service import (
        LlmCacheCollectionService,
    )
except Exception:  # pragma: no cover - lightweight deployments
    LlmCacheCollectionService = None
try:
    from app.modules.qdrant.qdrant_schema import CacheScope
except Exception:  # pragma: no cover - lightweight deployments
    CacheScope = None
try:
    from app.modules.qdrant.retention_policy import (
        calculate_ttl_seconds,
        compute_retention_value,
        estimate_provider_cost,
    )
except Exception:  # pragma: no cover - lightweight deployments
    calculate_ttl_seconds = None
    compute_retention_value = None
    estimate_provider_cost = None
from app.modules.redis.redis_service import RedisService

try:
    from app.modules.reranking.reranker_service import RerankerService
except Exception:  # pragma: no cover - lightweight deployments
    RerankerService = None
try:
    from app.modules.shadow_cache.shadow_cache_schema import (
        ShadowCacheEvaluationCreate,
        ShadowMatchType,
    )
    from app.modules.shadow_cache.shadow_cache_service import ShadowCacheService
except Exception:  # pragma: no cover - lightweight deployments
    ShadowCacheEvaluationCreate = None
    ShadowMatchType = None
    ShadowCacheService = None
try:
    from app.modules.verifier.judge_service import JudgeService
except Exception:  # pragma: no cover - lightweight deployments
    JudgeService = None

logger = logging.getLogger(__name__)


def _upstream_attempt_fields(exc: BaseException) -> dict[str, Any]:
    """Extract transient upstream-limit fields from a provider exception."""
    observation = getattr(exc, "upstream_observation", None)
    if not isinstance(observation, dict):
        return {}
    fields: dict[str, Any] = {}
    retry_after = observation.get("retry_after_seconds")
    if isinstance(retry_after, int):
        fields["upstream_retry_after_seconds"] = retry_after
    if observation.get("rate_limit_headers_present") or observation.get(
        "observed_throttle"
    ):
        fields["upstream_limit_observed"] = True
    return fields


def _backend_numeric_attr(backend: Any, name: str, default: float) -> float:
    """Read a numeric backend knob, ignoring MagicMock/None test doubles."""
    value = getattr(backend, name, None)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(default)


def is_mock_response(response: ChatCompletionResponse | None) -> bool:
    if not response or not response.choices:
        return False
    if response.system_fingerprint == "mock":
        return True
    first_choice = response.choices[0]
    if (
        first_choice.message
        and first_choice.message.content
        and first_choice.message.content.strip() == MOCK_RESPONSE_TEXT.strip()
    ):
        return True
    return False


def _chunk_has_content(chunk: ChatCompletionChunk) -> bool:
    """Whether a streamed chunk already committed user-visible output.

    Failover is only safe while the client has received nothing it would have to
    unsee: role-only deltas and usage-only chunks can be followed by another
    provider's chunk, but content, reasoning, or tool calls cannot.
    """
    for choice in chunk.choices or []:
        delta = choice.delta
        if delta is None:
            continue
        if delta.content or delta.reasoning_content or delta.tool_calls:
            return True
    return False


class LlmRouterService:
    def __init__(
        self,
        llm_provider_service: LlmProviderService,
        embedding_service: EmbeddingService | None,
        llm_cache_service: LlmCacheCollectionService | None,
        redis_service: RedisService | None,
        reranker_service: RerankerService | None,
        intent_classifier_service: IntentClassifierService | None,
        entity_extractor_service: EntityExtractorService | None,
        llm_usage_service: LlmUsageService,
        llm_quota_service: LlmQuotaService | None = None,
        gateway_requests_service: GatewayRequestsService | None = None,
        shadow_cache_service: ShadowCacheService | None = None,
        judge_service: JudgeService | None = None,
        cache_audit_service: CacheAuditService | None = None,
        prompt_optimizer: PromptOptimizer | None = None,
        pii_scrubber: PiiScrubberService | None = None,
        guardrails_service: GuardrailsService | None = None,
        tenant_policy_service: TenantPolicyService | None = None,
        provider_credential_service=None,
    ) -> None:
        self.llm_provider_service = llm_provider_service
        self.embedding_service = embedding_service
        self.llm_cache_service = llm_cache_service
        self.redis_service = redis_service
        self.reranker_service = reranker_service
        self.intent_classifier_service = intent_classifier_service
        self.entity_extractor_service = entity_extractor_service
        self.llm_usage_service = llm_usage_service
        self.llm_quota_service = llm_quota_service
        self.gateway_requests_service = gateway_requests_service
        self.shadow_cache_service = shadow_cache_service
        self.judge_service = judge_service
        self.cache_audit_service = cache_audit_service
        self.prompt_optimizer = prompt_optimizer or PromptOptimizer()
        self.pii_scrubber = pii_scrubber or PiiScrubberService()
        self.guardrails_service = guardrails_service or GuardrailsService()
        self.tenant_policy_service = tenant_policy_service
        self.provider_credential_service = provider_credential_service
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._embedding_cache: OrderedDict[
            str, tuple[list[float] | None, dict[str, list] | None]
        ] = OrderedDict()
        self._max_embedding_cache_size = 1000

    async def _resolve_byok_credential(
        self, request: ChatCompletionRequest, service_name: str
    ) -> ResolvedProviderCredential | None:
        """Resolve a tenant credential once per request, before any upstream call.

        A missing credential means the platform key may be used. A *present but
        unusable* one raises a client-visible error instead of silently billing
        the operator (ADR 0005, decision 5).
        """
        if (
            self.provider_credential_service is None
            or not config.BYOK_ENABLED
            or not getattr(request, "tenant_id", None)
        ):
            return None
        try:
            return await asyncio.to_thread(
                self.provider_credential_service.resolve_for_call,
                request.tenant_id or ANONYMOUS_TENANT,
                normalize_provider(service_name),
            )
        except ProviderCredentialError as exc:
            raise HTTPException(
                status_code=403,
                detail={
                    "message": str(exc),
                    "error_code": "byok_credential_unavailable",
                },
            ) from exc

    @staticmethod
    def _filter_byok_candidates(candidates, credential) -> list:
        """A tenant key must never be replayed at a different provider."""
        if credential is None:
            return candidates
        filtered = [
            c
            for c in candidates
            if normalize_provider(c.service) == credential.provider
        ]
        if not filtered:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": (
                        f"BYOK credential is for provider '{credential.provider}' "
                        f"and cannot be used with '{candidates[0].service}'."
                    ),
                    "error_code": "byok_provider_mismatch",
                },
            )
        return filtered

    @staticmethod
    def _breaker_key(service: str, credential) -> str:
        """Scope breakers by credential so a bad tenant key cannot trip others."""
        if credential is None:
            return service
        return f"{service}#byok:{credential.credential_id}"

    def clear_embedding_cache(self) -> None:
        self._embedding_cache.clear()

    def _create_background_task(
        self, coro: Coroutine[Any, Any, Any]
    ) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    def _record_cache_savings_metrics(
        self,
        *,
        response: ChatCompletionResponse | None,
        request: ChatCompletionRequest,
        service_name: str,
        layer: str,
        lookup_ms: float | None,
    ) -> None:
        """Record estimated provider cost/latency avoided by a cache hit."""
        try:
            if response is None:
                return
            usage = response.usage
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            model = str(
                getattr(response, "model", None) or getattr(request, "model", "") or ""
            )
            cost_saved = calculate_cost(
                str(service_name or getattr(request, "service_name", "") or ""),
                model,
                prompt_tokens,
                completion_tokens,
            )
            lookup_seconds = max(0.0, float(lookup_ms or 0.0) / 1000.0)
            time_saved = max(0.0, estimated_provider_latency_seconds() - lookup_seconds)
            record_cache_savings(
                layer,
                time_saved_seconds=time_saved,
                cost_saved_usd=cost_saved,
            )
        except Exception:  # instrumentation must never affect cache serving
            logger.debug("Failed to record cache savings metrics", exc_info=True)

    def _record_cache_hit(self, response: ChatCompletionResponse | None) -> None:
        """Bump the served entry's hit count and retention score, off the path.

        Only the serving path calls this — the shadow evaluator's lookups are
        hypothetical and must not make entries look popular.
        """
        if not response or not self.llm_cache_service:
            return
        cache_info = response.cache_info or {}
        point_id = cache_info.get("point_id")
        if not cache_info.get("cache_hit") or not point_id:
            return
        if not config.CACHE_RETENTION_ENABLED:
            return
        self._create_background_task(
            asyncio.to_thread(self.llm_cache_service.record_hit, point_id)
        )

    @staticmethod
    def _strip_leaky_cache_info_fields(cache_info: dict[str, Any] | None) -> None:
        """Remove matched-other-request prompt text from cache_info sent to clients.

        ``top_1_prompt`` / ``top_2_prompt`` / ``top_3_prompt`` hold the prompt
        text of *other* cached requests used during semantic matching. They must
        never be returned to the requesting client (cross-user data leak).
        """
        if not cache_info:
            return
        for key in ("top_1_prompt", "top_2_prompt", "top_3_prompt"):
            cache_info.pop(key, None)

    async def shutdown(self) -> None:
        """
        Close the service in the dependencies shutdown event, waiting for any background tasks to finish.
        """
        if self._background_tasks:
            logger.info(
                f"Waiting for {len(self._background_tasks)} background tasks to complete..."
            )
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)

    async def _call_provider_with_retry(
        self,
        request: ChatCompletionRequest,
        service_name: str,
        max_retries: int | None = None,
        timeout_seconds: float | None = None,
        fallback_service: str | None = None,
        fallback_model: str | None = None,
        api_key: str | None = None,
        exact_hash: str | None = None,
        timeout_budget_ms: float | None = None,
        provider_api_key: str | None = None,
        credential: ResolvedProviderCredential | None = None,
    ) -> tuple[ChatCompletionResponse | None, str, str]:
        max_retries = max_retries if max_retries is not None else config.LLM_MAX_RETRIES
        timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else config.LLM_PROVIDER_TIMEOUT_SECONDS
        )
        fallback_service = (
            fallback_service
            if fallback_service is not None
            else config.FALLBACK_LLM_SERVICE
        )
        fallback_model = (
            fallback_model if fallback_model is not None else config.FALLBACK_LLM_MODEL
        )
        fallback = config.USE_FALLBACK_LLM

        async def attempt_call(svc: str, req: ChatCompletionRequest):
            span_attrs = {
                GEN_AI_SYSTEM: svc,
                GEN_AI_REQUEST_MODEL: req.model,
                GEN_AI_REQUEST_TEMPERATURE: req.temperature,
                GEN_AI_REQUEST_MAX_TOKENS: req.max_tokens,
            }
            with trace_span(SPAN_PROVIDER_CALL, span_attrs) as span:
                llm_req = req.model_copy(deep=True)
                for key in ["session_id", "conversation_id"]:
                    if hasattr(llm_req, key):
                        delattr(llm_req, key)

                # Only pass the per-call key when one exists: lightweight test
                # doubles implement the original single-argument signature.
                def call_adapter(method):
                    if provider_api_key is None:
                        return method(llm_req)
                    return method(llm_req, provider_api_key)

                if svc in ["gemini", "google-genai"]:
                    res = await call_adapter(
                        self.llm_provider_service.generate_gemini_completion
                    )
                elif svc == "openai":
                    res = await call_adapter(
                        self.llm_provider_service.generate_openai_completion
                    )
                elif svc == "groq":
                    res = await call_adapter(
                        self.llm_provider_service.generate_groq_completion
                    )
                elif svc == "openrouter":
                    res = await call_adapter(
                        self.llm_provider_service.generate_openrouter_completion
                    )
                elif svc == "ollama":
                    res = await call_adapter(
                        self.llm_provider_service.generate_ollama_completion
                    )
                elif svc in ["claude", "anthropic"]:
                    res = await call_adapter(
                        self.llm_provider_service.generate_claude_completion
                    )
                else:
                    logger.error(f"Unsupported LLM service: {svc}")
                    raise HTTPException(
                        status_code=400, detail=f"Unsupported LLM service: {svc}"
                    )
                if span.is_recording() and hasattr(res, "usage") and res.usage:
                    span.set_attribute(
                        GEN_AI_USAGE_PROMPT_TOKENS, res.usage.prompt_tokens
                    )
                    span.set_attribute(
                        GEN_AI_USAGE_COMPLETION_TOKENS, res.usage.completion_tokens
                    )
                    span.set_attribute(
                        GEN_AI_USAGE_TOTAL_TOKENS, res.usage.total_tokens
                    )
                return res

        t_budget_start = time.monotonic()
        t_primary_start = time.perf_counter()

        # Build candidate target list: intelligent alias resolution or primary + fallback
        if model_registry.is_alias(request.model):
            candidates = model_registry.resolve_targets(service_name, request.model)
        else:
            candidates = [ModelTarget(service=service_name, model=request.model)]
            if str(fallback).lower() == "true" and fallback_service:
                candidates.append(
                    ModelTarget(
                        service=fallback_service,
                        model=fallback_model or request.model,
                    )
                )

        allowed_providers = getattr(request, "allowed_providers", None)
        if allowed_providers is not None:
            candidates = [
                c for c in candidates if c.service.strip().lower() in allowed_providers
            ]
            if not candidates:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "message": "Requested provider is not available for anonymous callers.",
                        "error_code": "provider_not_allowed",
                    },
                )

        candidates = self._filter_byok_candidates(candidates, credential)

        # Resolve per-tenant concurrency cap from quota rules so no single
        # tenant can exhaust the global/provider bulkheads. Cached for 15s so
        # the guard's earlier check_quota call warms it.
        _max_rpm, _max_tpm, tenant_max_concurrency = (None, None, None)
        if self.llm_quota_service is not None:
            try:
                (
                    _max_rpm,
                    _max_tpm,
                    tenant_max_concurrency,
                ) = await self.llm_quota_service.get_applicable_limits(
                    provider=service_name,
                    model=request.model,
                    user=request.user_id,
                    tenant_id=request.tenant_id,
                )
            except Exception:
                # Fail open: if the DB is unreachable, no tenant concurrency cap.
                tenant_max_concurrency = None

        last_exception: BaseException | None = None
        attempts: list[dict[str, Any]] = []

        def _diagnostics() -> dict[str, Any]:
            return build_routing_diagnostics(
                requested_provider=service_name,
                requested_model=request.model,
                attempts=attempts,
            )

        for idx, candidate in enumerate(candidates):
            # 1. Timeout budget propagation check
            if timeout_budget_ms is not None:
                elapsed_s = time.monotonic() - t_budget_start
                remaining_s = (timeout_budget_ms / 1000.0) - elapsed_s
                if remaining_s <= 0.05:
                    attempts.append(
                        make_attempt(
                            service=candidate.service,
                            model=candidate.model,
                            outcome="skipped",
                            reason="timeout_budget",
                        )
                    )
                    exc = HTTPException(
                        status_code=504,
                        detail="Request timeout budget exceeded before upstream dispatch.",
                    )
                    attach_routing_diagnostics(exc, _diagnostics())
                    raise exc
                current_timeout = min(timeout_seconds, max(0.1, remaining_s))
            else:
                current_timeout = timeout_seconds

            # 2. Circuit breaker check
            breaker = circuit_breaker_registry.get_breaker(
                self._breaker_key(candidate.service, credential)
            )
            if not breaker.can_execute():
                attempts.append(
                    make_attempt(
                        service=candidate.service,
                        model=candidate.model,
                        outcome="skipped",
                        reason="circuit_open",
                    )
                )
                logger.warning(
                    f"Circuit breaker for provider '{candidate.service}' is OPEN. Fast-skipping."
                )
                if idx < len(candidates) - 1:
                    continue
                exc = CircuitBreakerOpenException(
                    candidate.service, breaker.remaining_recovery_time()
                )
                attach_routing_diagnostics(exc, _diagnostics())
                raise exc

            # 3. Bulkhead acquisition & dispatch
            target_req = request.model_copy(deep=True)
            target_req.model = candidate.model

            try:
                async with bulkhead_manager.acquire(
                    candidate.service,
                    timeout=getattr(config, "BULKHEAD_ACQUIRE_TIMEOUT_SECONDS", 0.0),
                    tenant_id=request.tenant_id,
                    max_concurrency=tenant_max_concurrency,
                ):
                    resp = await execute_with_retry(
                        attempt_call,
                        candidate.service,
                        target_req,
                        timeout_seconds=current_timeout,
                        max_retries=max_retries if idx == 0 else 0,
                    )
                    breaker.record_success()
                    if credential is not None:
                        emit_byok_credential_used(
                            credential_id=credential.credential_id,
                            tenant_id=credential.tenant_id,
                            provider=credential.provider,
                            label=credential.label,
                            key_suffix=credential.key_suffix,
                            model=candidate.model,
                        )
                    used_model = (
                        resp.model if (resp and resp.model) else candidate.model
                    )
                    degradation = "none" if idx == 0 else "provider_fallback"
                    attempts.append(
                        make_attempt(
                            service=candidate.service,
                            model=used_model,
                            outcome="success",
                            reason="ok",
                        )
                    )
                    if resp:
                        resp._degradation_state = degradation
                        resp._routing_diagnostics = _diagnostics()
                        resp._resolved_provider = candidate.service
                        resp._resolved_model = used_model
                    return resp, candidate.service, used_model
            except BulkheadLimitExceededException as bhe:
                last_exception = bhe
                attempts.append(
                    make_attempt(
                        service=candidate.service,
                        model=candidate.model,
                        outcome="skipped",
                        reason="bulkhead_saturated",
                        status_code=bhe.status_code,
                    )
                )
                if idx < len(candidates) - 1:
                    logger.warning(
                        f"Bulkhead saturated for '{candidate.service}'. Trying next candidate."
                    )
                    continue
                attach_routing_diagnostics(bhe, _diagnostics())
                raise bhe
            except Exception as e:
                breaker.record_failure(e)
                last_exception = e
                classified_error = classify_provider_error(e, candidate.service)
                attempts.append(
                    make_attempt(
                        service=candidate.service,
                        model=candidate.model,
                        outcome="error",
                        reason=str(
                            classified_error.get("error_code") or "provider_error"
                        ),
                        status_code=e.status_code
                        if isinstance(e, HTTPException)
                        else 500,
                        **_upstream_attempt_fields(e),
                    )
                )

                # Client error fast fail (400, 401, 403)
                if (
                    isinstance(e, HTTPException)
                    and e.status_code in (400, 401, 403)
                    and not model_registry.is_alias(request.model)
                ):
                    logger.error(
                        f"Fatal error {e.status_code} from {candidate.service}. Failing immediately."
                    )
                    emit_provider_failure(
                        provider=candidate.service,
                        model=candidate.model,
                        error_code=classified_error.get("error_code"),
                        status_code=e.status_code,
                        detail=str(e.detail)[:500],
                        tenant_id=request.tenant_id,
                        final=True,
                    )
                    attach_routing_diagnostics(e, _diagnostics())
                    raise e

                primary_status = e.status_code if isinstance(e, HTTPException) else 500
                primary_err = str(e.detail) if isinstance(e, HTTPException) else str(e)
                # Event bus seam: one event per failed upstream attempt; `final`
                # marks the attempt the caller ultimately fails on.
                emit_provider_failure(
                    provider=candidate.service,
                    model=candidate.model,
                    error_code=classified_error.get("error_code"),
                    status_code=primary_status,
                    detail=primary_err[:500],
                    tenant_id=request.tenant_id,
                    final=idx >= len(candidates) - 1,
                )
                self._create_background_task(
                    self._log_usage(
                        request=request,
                        response=None,
                        service_name=candidate.service,
                        start_time=t_primary_start,
                        exact_hash=exact_hash or self._generate_cache_key(request),
                        api_key=api_key,
                        model=candidate.model,
                        is_success=False,
                        status_code=primary_status,
                        error_message=primary_err,
                    )
                )

                if idx < len(candidates) - 1:
                    logger.warning(
                        f"Target {candidate.service}/{candidate.model} failed: {e}. Trying next candidate."
                    )
                    continue
            finally:
                # Release the HALF_OPEN probe permit on every non-dispatch path
                # (bulkhead shed, budget abort, cancellation). A resolved probe
                # already cleared it in record_success/record_failure.
                breaker.release_probe()

        # All candidates exhausted: classify structured error
        last_svc = candidates[-1].service if candidates else service_name
        classified = classify_provider_error(
            last_exception or RuntimeError("All provider targets failed"), last_svc
        )
        exc = HTTPException(
            status_code=classified["status_code"],
            detail={
                "message": classified["message"],
                "error_code": classified["error_code"],
                "provider": last_svc,
            },
            headers=self._retry_after_header(candidates, classified) or None,
        )
        attach_routing_diagnostics(exc, _diagnostics())
        raise exc

    def _retry_after_header(
        self,
        candidates: list[ModelTarget],
        classified: dict[str, Any],
    ) -> dict[str, str]:
        """`Retry-After` for a terminal upstream failure, or nothing if unusable.

        Every candidate failed, so the honest wait is the longest circuit-breaker
        recovery window still counting down: retrying before it expires just hits
        the same open breakers. With no open breaker the upstream is merely
        unhealthy right now, so advertise the configured default backoff. Errors
        that are not retryable at all (a 400 from the provider) carry no header --
        telling a client to retry a request that will fail again only wastes its
        budget.
        """
        if not classified.get("retryable"):
            return {}

        recovery = (
            max(
                (
                    circuit_breaker_registry.get_breaker(
                        candidate.service
                    ).remaining_recovery_time()
                )
                for candidate in candidates
            )
            if candidates
            else 0.0
        )
        seconds = (
            max(1, math.ceil(recovery))
            if recovery > 0
            else max(1, int(getattr(config, "RETRY_AFTER_DEFAULT_SECONDS", 5)))
        )
        return {"Retry-After": str(seconds)}

    async def _stream_from_provider_with_fallback(
        self,
        request: ChatCompletionRequest,
        service_name: str,
        fallback_service: str | None = None,
        fallback_model: str | None = None,
        api_key: str | None = None,
        exact_hash: str | None = None,
        timeout_budget_ms: float | None = None,
        provider_api_key: str | None = None,
        credential: ResolvedProviderCredential | None = None,
    ) -> AsyncIterator[tuple[ChatCompletionChunk, str, str]]:
        """
        Streams chunks from the candidate providers (alias targets or primary+fallback).
        Fast-skips providers whose circuit breaker is OPEN.
        Yields (chunk, actual_service_name, actual_model_name).
        """
        fallback_service = (
            fallback_service
            if fallback_service is not None
            else config.FALLBACK_LLM_SERVICE
        )
        fallback_model = (
            fallback_model if fallback_model is not None else config.FALLBACK_LLM_MODEL
        )
        fallback = config.USE_FALLBACK_LLM

        def clean_req(
            req: ChatCompletionRequest, model: str | None = None
        ) -> ChatCompletionRequest:
            llm_req = req.model_copy(deep=True)
            if model:
                llm_req.model = model
            for key in ["session_id", "conversation_id"]:
                if hasattr(llm_req, key):
                    delattr(llm_req, key)
            return llm_req

        t_primary_start = time.perf_counter()
        t_budget_start = time.monotonic()

        # Build candidate target list: intelligent alias resolution or primary + fallback
        if model_registry.is_alias(request.model):
            candidates = model_registry.resolve_targets(service_name, request.model)
        else:
            candidates = [ModelTarget(service=service_name, model=request.model)]
            if str(fallback).lower() == "true" and fallback_service:
                candidates.append(
                    ModelTarget(
                        service=fallback_service,
                        model=fallback_model or request.model,
                    )
                )

        allowed_providers = getattr(request, "allowed_providers", None)
        if allowed_providers is not None:
            candidates = [
                c for c in candidates if c.service.strip().lower() in allowed_providers
            ]
            if not candidates:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "message": "Requested provider is not available for anonymous callers.",
                        "error_code": "provider_not_allowed",
                    },
                )

        candidates = self._filter_byok_candidates(candidates, credential)

        # Resolve per-tenant concurrency cap from quota rules so no single
        # tenant can exhaust the global/provider bulkheads. Cached for 15s so
        # the guard's earlier check_quota call warms it.
        _max_rpm, _max_tpm, tenant_max_concurrency = (None, None, None)
        if self.llm_quota_service is not None:
            try:
                (
                    _max_rpm,
                    _max_tpm,
                    tenant_max_concurrency,
                ) = await self.llm_quota_service.get_applicable_limits(
                    provider=service_name,
                    model=request.model,
                    user=request.user_id,
                    tenant_id=request.tenant_id,
                )
            except Exception:
                # Fail open: if the DB is unreachable, no tenant concurrency cap.
                tenant_max_concurrency = None

        last_exception: BaseException | None = None
        attempts: list[dict[str, Any]] = []

        def _diagnostics() -> dict[str, Any]:
            return build_routing_diagnostics(
                requested_provider=service_name,
                requested_model=request.model,
                attempts=attempts,
            )

        for idx, candidate in enumerate(candidates):
            # 1. Budget check
            if timeout_budget_ms is not None:
                elapsed_s = time.monotonic() - t_budget_start
                remaining_s = (timeout_budget_ms / 1000.0) - elapsed_s
                if remaining_s <= 0.05:
                    attempts.append(
                        make_attempt(
                            service=candidate.service,
                            model=candidate.model,
                            outcome="skipped",
                            reason="timeout_budget",
                        )
                    )
                    exc = HTTPException(
                        status_code=504,
                        detail="Request timeout budget exceeded before streaming dispatch.",
                    )
                    attach_routing_diagnostics(exc, _diagnostics())
                    raise exc

            # 2. Circuit breaker check
            breaker = circuit_breaker_registry.get_breaker(
                self._breaker_key(candidate.service, credential)
            )
            if not breaker.can_execute():
                attempts.append(
                    make_attempt(
                        service=candidate.service,
                        model=candidate.model,
                        outcome="skipped",
                        reason="circuit_open",
                    )
                )
                logger.warning(
                    f"Circuit breaker for provider '{candidate.service}' is OPEN. Fast-skipping stream candidate."
                )
                if idx < len(candidates) - 1:
                    continue
                exc = CircuitBreakerOpenException(
                    candidate.service, breaker.remaining_recovery_time()
                )
                attach_routing_diagnostics(exc, _diagnostics())
                raise exc

            # 3. Bulkhead acquisition & stream dispatch
            candidate_stream = None
            try:
                async with bulkhead_manager.acquire(
                    candidate.service,
                    timeout=getattr(config, "BULKHEAD_ACQUIRE_TIMEOUT_SECONDS", 0.0),
                    tenant_id=request.tenant_id,
                    max_concurrency=tenant_max_concurrency,
                ):
                    candidate_req = clean_req(request, model=candidate.model)
                    actual_service = candidate.service
                    actual_model = candidate.model

                    if provider_api_key is None:
                        candidate_stream = self.llm_provider_service.generate_stream(
                            candidate_req, service_name=candidate.service
                        )
                    else:
                        candidate_stream = self.llm_provider_service.generate_stream(
                            candidate_req,
                            service_name=candidate.service,
                            provider_api_key=provider_api_key,
                        )
                    candidate_iter = candidate_stream.__aiter__()
                    first_chunk = None
                    content_emitted = False

                    def _chunk_timeout(base_timeout: float) -> float | None:
                        """Idle deadline for the next chunk, capped by the budget."""
                        timeout = base_timeout
                        if timeout_budget_ms is not None:
                            elapsed_s = time.monotonic() - t_budget_start
                            remaining_s = (timeout_budget_ms / 1000.0) - elapsed_s
                            if remaining_s <= 0.05:
                                raise HTTPException(
                                    status_code=504,
                                    detail="Request timeout budget exceeded during streaming.",
                                )
                            timeout = min(timeout, max(0.1, remaining_s))
                        return timeout if timeout > 0 else None

                    async def _next_chunk(iterator, base_timeout: float):
                        timeout = _chunk_timeout(base_timeout)
                        if timeout is not None:
                            return await asyncio.wait_for(
                                iterator.__anext__(), timeout=timeout
                            )
                        return await iterator.__anext__()

                    try:
                        first_chunk = await _next_chunk(
                            candidate_iter, config.LLM_PROVIDER_TIMEOUT_SECONDS
                        )
                    except StopAsyncIteration:
                        breaker.record_success()
                        attempts.append(
                            make_attempt(
                                service=candidate.service,
                                model=candidate.model,
                                outcome="success",
                                reason="ok",
                            )
                        )
                        return
                    except Exception as e:
                        breaker.record_failure(e)
                        last_exception = e
                        classified_error = classify_provider_error(e, candidate.service)
                        attempts.append(
                            make_attempt(
                                service=candidate.service,
                                model=candidate.model,
                                outcome="error",
                                reason=str(
                                    classified_error.get("error_code")
                                    or "provider_error"
                                ),
                                status_code=(
                                    e.status_code
                                    if isinstance(e, HTTPException)
                                    else 500
                                ),
                                **_upstream_attempt_fields(e),
                            )
                        )

                        if (
                            isinstance(e, HTTPException)
                            and e.status_code in (400, 401, 403)
                            and not model_registry.is_alias(request.model)
                        ):
                            logger.error(
                                f"Fatal error {e.status_code} from streaming {candidate.service}. Failing immediately."
                            )
                            attach_routing_diagnostics(e, _diagnostics())
                            raise e

                        primary_status = (
                            e.status_code if isinstance(e, HTTPException) else 500
                        )
                        primary_err = (
                            str(e.detail) if isinstance(e, HTTPException) else str(e)
                        )
                        self._create_background_task(
                            self._log_usage(
                                request=request,
                                response=None,
                                service_name=candidate.service,
                                start_time=t_primary_start,
                                exact_hash=exact_hash
                                or self._generate_cache_key(request),
                                api_key=api_key,
                                model=candidate.model,
                                is_success=False,
                                status_code=primary_status,
                                error_message=primary_err,
                            )
                        )

                        if idx < len(candidates) - 1:
                            logger.warning(
                                f"Streaming candidate {candidate.service} failed before first chunk: {e}. Trying next."
                            )
                            continue

                        # Last candidate failed
                        classified = classify_provider_error(e, candidate.service)
                        exc = HTTPException(
                            status_code=classified["status_code"],
                            detail={
                                "message": classified["message"],
                                "error_code": classified["error_code"],
                                "provider": candidate.service,
                            },
                            headers=self._retry_after_header(candidates, classified)
                            or None,
                        )
                        attach_routing_diagnostics(exc, _diagnostics())
                        raise exc

                    # First chunk successfully received!
                    if first_chunk:
                        if first_chunk.model:
                            actual_model = first_chunk.model
                        # Tag the chunk with the provider-path degradation state so
                        # the controller can emit the right response header before
                        # the SSE body starts.
                        first_chunk._degradation_state = (
                            "none" if idx == 0 else "provider_fallback"
                        )
                        attempts.append(
                            make_attempt(
                                service=actual_service,
                                model=actual_model,
                                outcome="success",
                                reason="ok",
                            )
                        )
                        first_chunk._routing_diagnostics = _diagnostics()
                        first_chunk._resolved_provider = actual_service
                        first_chunk._resolved_model = actual_model
                        content_emitted = content_emitted or _chunk_has_content(
                            first_chunk
                        )
                        yield first_chunk, actual_service, actual_model

                    try:
                        while True:
                            try:
                                chunk = await _next_chunk(
                                    candidate_iter,
                                    config.LLM_STREAM_CHUNK_TIMEOUT_SECONDS,
                                )
                            except StopAsyncIteration:
                                break
                            if chunk.model:
                                actual_model = chunk.model
                            content_emitted = content_emitted or _chunk_has_content(
                                chunk
                            )
                            yield chunk, actual_service, actual_model
                    except Exception as e:
                        # A provider can die after the response has started. That is
                        # still a provider failure, so it counts against the breaker
                        # even though the failure cannot always be routed around.
                        breaker.record_failure(e)
                        last_exception = e
                        self._create_background_task(
                            self._log_usage(
                                request=request,
                                response=None,
                                service_name=candidate.service,
                                start_time=t_primary_start,
                                exact_hash=exact_hash
                                or self._generate_cache_key(request),
                                api_key=api_key,
                                model=candidate.model,
                                is_success=False,
                                status_code=(
                                    e.status_code
                                    if isinstance(e, HTTPException)
                                    else 500
                                ),
                                error_message=(
                                    str(e.detail)
                                    if isinstance(e, HTTPException)
                                    else str(e)
                                ),
                            )
                        )

                        # Nothing user-visible was sent yet: the next candidate can
                        # still answer, which is what the pre-first-chunk path does.
                        if not content_emitted and idx < len(candidates) - 1:
                            logger.warning(
                                f"Streaming candidate {candidate.service} broke "
                                f"mid-stream before any content: {e}. Trying next."
                            )
                            continue

                        logger.error(
                            f"Streaming candidate {candidate.service} failed after "
                            f"{'content was' if content_emitted else 'the stream was'} "
                            f"emitted: {e}. Cannot fail over safely."
                        )
                        classified = classify_provider_error(e, candidate.service)
                        attempts.append(
                            make_attempt(
                                service=candidate.service,
                                model=candidate.model,
                                outcome="error",
                                reason=str(
                                    classified.get("error_code") or "provider_error"
                                ),
                                status_code=(
                                    e.status_code
                                    if isinstance(e, HTTPException)
                                    else 500
                                ),
                                **_upstream_attempt_fields(e),
                            )
                        )
                        exc = HTTPException(
                            status_code=classified["status_code"],
                            detail={
                                "message": classified["message"],
                                "error_code": classified["error_code"],
                                "provider": candidate.service,
                            },
                            # Content already went out, so the client decides whether
                            # to retry; if this failure just tripped the breaker the
                            # hint is its recovery window.
                            headers=self._retry_after_header(candidates, classified)
                            or None,
                        )
                        attach_routing_diagnostics(exc, _diagnostics())
                        raise exc from e

                    # Only a stream that ran to completion proves the provider is
                    # healthy; the first chunk alone does not.
                    breaker.record_success()
                    if credential is not None:
                        emit_byok_credential_used(
                            credential_id=credential.credential_id,
                            tenant_id=credential.tenant_id,
                            provider=credential.provider,
                            label=credential.label,
                            key_suffix=credential.key_suffix,
                            model=candidate.model,
                        )
                    return

            except BulkheadLimitExceededException as bhe:
                last_exception = bhe
                attempts.append(
                    make_attempt(
                        service=candidate.service,
                        model=candidate.model,
                        outcome="skipped",
                        reason="bulkhead_saturated",
                        status_code=bhe.status_code,
                    )
                )
                if idx < len(candidates) - 1:
                    logger.warning(
                        f"Bulkhead saturated for streaming '{candidate.service}'. Trying next."
                    )
                    continue
                attach_routing_diagnostics(bhe, _diagnostics())
                raise bhe
            finally:
                # A timed-out __anext__ leaves the provider generator suspended.
                # Close it so its HTTP response is released even on failover.
                if candidate_stream is not None:
                    aclose = getattr(candidate_stream, "aclose", None)
                    if aclose is not None:
                        try:
                            await aclose()
                        except Exception:
                            logger.debug(
                                "Failed to close provider stream", exc_info=True
                            )
                # See _call_provider_with_retry: never leave a HALF_OPEN probe
                # permit claimed when no chunk was ever dispatched.
                breaker.release_probe()

        last_svc = candidates[-1].service if candidates else service_name
        classified = classify_provider_error(
            last_exception or RuntimeError("All streaming candidates failed"), last_svc
        )
        exc = HTTPException(
            status_code=classified["status_code"],
            detail={
                "message": classified["message"],
                "error_code": classified["error_code"],
                "provider": last_svc,
            },
            headers=self._retry_after_header(candidates, classified) or None,
        )
        attach_routing_diagnostics(exc, _diagnostics())
        raise exc

    def _generate_cache_key(self, request: ChatCompletionRequest) -> str:
        # use the version keys in the cache key in future to invalidate older cache keys
        # embedding version
        # cache key version
        messages_list = []
        for msg in request.messages:
            msg_dict: dict[str, Any] = {
                "role": msg.role,
                "content": msg.content,
            }
            if msg.reasoning_content:
                msg_dict["reasoning_content"] = msg.reasoning_content
            if msg.name:
                msg_dict["name"] = msg.name
            if msg.tool_call_id:
                msg_dict["tool_call_id"] = msg.tool_call_id
            if msg.tool_calls:
                msg_dict["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
            if msg.content_parts:
                # Exact opt-in caching must distinguish different images/documents
                # even though the text-only prompt and embedding do not include them.
                msg_dict["content_parts"] = content_parts_digest(msg.content_parts)
            messages_list.append(msg_dict)

        key_dict = {
            "cache_key_version": CACHE_KEY_VERSION,
            "service_name": request.service_name,
            "model": request.model,
            "temperature": request.temperature,
            "user_id": request.user_id,
            "tenant_id": request.tenant_id,
            "session_id": request.session_id,
            "conversation_id": request.conversation_id,
            "response_format": request.response_format,
            "reasoning_effort": request.reasoning_effort,
            "thinking": request.thinking,
            "thinking_budget": request.thinking_budget,
            "max_tokens": request.max_tokens,
            "stop": request.stop,
            "top_p": request.top_p,
            "presence_penalty": request.presence_penalty,
            "frequency_penalty": request.frequency_penalty,
            "logit_bias": request.logit_bias,
            "seed": request.seed,
            "logprobs": request.logprobs,
            "top_logprobs": request.top_logprobs,
            "parallel_tool_calls": request.parallel_tool_calls,
            "metadata": request.metadata,
            "stream_options": request.stream_options,
            "extra_body": request.extra_body,
            "tools": (
                [t.model_dump() for t in request.tools] if request.tools else None
            ),
            "tool_choice": (
                request.tool_choice
                if isinstance(request.tool_choice, (str, int, float, bool, type(None)))
                else json.dumps(request.tool_choice, sort_keys=True)
            ),
            "messages": messages_list,
        }
        key_str = json.dumps(key_dict, sort_keys=True)
        return hashlib.sha256(key_str.encode()).hexdigest()

    async def _get_embeddings(
        self, text: str, get_sparse: bool = True, prefix: str = ""
    ) -> tuple[list[float] | None, dict[str, list] | None]:
        if not text or self.embedding_service is None:
            return None, None

        cache_key = f"{prefix}:{get_sparse}:{hashlib.sha256(text.encode()).hexdigest()}"
        if cache_key in self._embedding_cache:
            self._embedding_cache.move_to_end(cache_key)
            return self._embedding_cache[cache_key]

        vec = await self.embedding_service.get_embedding_async(f"{prefix}{text}")
        if get_sparse:
            sparse = await asyncio.to_thread(
                self.embedding_service.get_sparse_embedding, text
            )
        else:
            sparse = None

        res = (vec, sparse)
        self._embedding_cache[cache_key] = res
        if len(self._embedding_cache) > self._max_embedding_cache_size:
            self._embedding_cache.popitem(last=False)
        return res

    def _prepare_prompts(self, request: ChatCompletionRequest) -> tuple[str, str, str]:
        prompt_parts = []
        for msg in request.messages:
            parts = []
            if msg.content:
                parts.append(msg.content)
            if msg.tool_calls:
                tc_str = ",".join(
                    [
                        f"{tc.function.name}({tc.function.arguments})"
                        for tc in msg.tool_calls
                    ]
                )
                parts.append(f"[tool_calls: {tc_str}]")
            if msg.tool_call_id:
                parts.append(f"[call_id: {msg.tool_call_id}]")
            content_desc = " ".join(parts) if parts else ""
            prompt_parts.append(f"{msg.role}: {content_desc}")

        prompt_text = PROMPT_SEGMENT_SEPARATOR.join(prompt_parts)
        prompt_text = f"{PROMPT_MODEL_PREFIX}{request.model}|{prompt_text}"

        system_messages = [
            msg.content
            for msg in request.messages
            if msg.role == "system" and msg.content
        ]
        system_prompt = "\n".join(system_messages) if system_messages else ""

        user_messages = [
            msg.content
            for msg in request.messages
            if msg.role == "user" and msg.content
        ]
        user_prompt = "\n".join(user_messages) if user_messages else ""

        return prompt_text, system_prompt, user_prompt

    async def _lookup_serving_cache(
        self,
        *,
        exact_hash: str,
        service_name: str,
        request: ChatCompletionRequest,
        prompt_text: str,
        breakdown: dict[str, Any],
    ) -> tuple[ChatCompletionResponse | None, dict | None]:
        """Shared serving-cache lookup: Redis exact → Qdrant exact → semantic.

        Returns ``(response, semantic_result)``. ``response`` is set on a
        hit (already ``_record_cache_hit``-counted by the caller when needed)
        and ``semantic_result`` is set on a full miss so the caller can
        reuse intent/embeddings/miss info for the provider path and the
        background cache write. ``breakdown`` is mutated with
        ``redis_exact_ms`` / ``qdrant_exact_ms`` entries.

        Used by ``_generate_completion_impl`` and ``_generate_stream_impl``
        so a new cache layer is added in exactly one place. Callers decide
        whether to early-return the response or stream it.
        """
        # 1. Try exact match from Redis first
        t_redis_start = time.perf_counter()
        try:
            response = await self._get_redis_exact_match(exact_hash, service_name)
        except Exception as e:
            logger.warning("Redis exact-match lookup failed; degrading to LLM: %s", e)
            mark_cache_degraded("redis_read_failed")
            response = None
        t_redis_end = time.perf_counter()
        breakdown["redis_exact_ms"] = round((t_redis_end - t_redis_start) * 1000, 2)
        if response:
            if config.cache_layer_enabled("redis"):
                record_cache_lookup("redis_exact", hit=True)
                self._record_cache_savings_metrics(
                    response=response,
                    request=request,
                    service_name=service_name,
                    layer="redis_exact",
                    lookup_ms=breakdown.get("redis_exact_ms"),
                )
            return response, None
        if config.cache_layer_enabled("redis"):
            record_cache_lookup("redis_exact", hit=False)

        # 2. Try Exact Match in Qdrant
        t_qdrant_exact_start = time.perf_counter()
        response, point_id, remaining_ttl = await self._get_qdrant_exact_match(
            exact_hash, request.tenant_id, prompt_text
        )
        t_qdrant_exact_end = time.perf_counter()
        breakdown["qdrant_exact_ms"] = round(
            (t_qdrant_exact_end - t_qdrant_exact_start) * 1000, 2
        )
        if response:
            if config.cache_layer_enabled("qdrant_exact"):
                record_cache_lookup("qdrant_exact", hit=True)
                self._record_cache_savings_metrics(
                    response=response,
                    request=request,
                    service_name=service_name,
                    layer="qdrant_exact",
                    lookup_ms=breakdown.get("qdrant_exact_ms"),
                )
            use_redis_exact_matching = config.cache_layer_enabled("redis")
            if use_redis_exact_matching:
                await self._save_to_redis_cache(
                    exact_hash,
                    response,
                    "Saving Qdrant exact search query matched response in Redis",
                    ttl=remaining_ttl,
                    save_to_redis=use_redis_exact_matching,
                    point_id=point_id,
                    tenant_id=request.tenant_id,
                )
            return response, None
        if config.cache_layer_enabled("qdrant_exact"):
            record_cache_lookup("qdrant_exact", hit=False)

        # 3. Try Semantic Match if Exact misses
        semantic_result = await self.evaluate_semantic_cache(request)
        if "latency_breakdown" in semantic_result:
            breakdown.update(semantic_result["latency_breakdown"])

        if semantic_result.get("response"):
            response = semantic_result["response"]
            source = (response.cache_info or {}).get("source")
            layer = "qdrant_fast" if source == "qdrant_fast_path" else "qdrant_semantic"
            record_cache_lookup(layer, hit=True)
            self._record_cache_savings_metrics(
                response=response,
                request=request,
                service_name=service_name,
                layer=layer,
                lookup_ms=(
                    (semantic_result.get("latency_breakdown") or {}).get(
                        "cache_lookup_total_ms"
                    )
                    or (semantic_result.get("latency_breakdown") or {}).get(
                        "semantic_search_ms"
                    )
                ),
            )
            self._strip_leaky_cache_info_fields(response.cache_info)
            return response, semantic_result
        if config.cache_layer_enabled("qdrant_semantic"):
            record_cache_lookup("qdrant_semantic", hit=False)

        return None, semantic_result

    async def get_exact_match(
        self, request: ChatCompletionRequest
    ) -> tuple[dict | None, str | None]:
        exact_hash = self._generate_cache_key(request)
        tenant_id = request.tenant_id
        if self.llm_cache_service:
            try:
                return await asyncio.to_thread(
                    self.llm_cache_service.search_exact,
                    exact_hash=exact_hash,
                    tenant_id=tenant_id,
                )
            except Exception:
                logger.exception("Qdrant exact search error")
                mark_cache_degraded("qdrant_exact_read_failed")
        return None, None

    async def get_intent_thresholds(
        self, intent: str | IntentEnum | None
    ) -> dict[str, float]:
        """Resolve active confidence thresholds for an intent: Redis override -> config -> fallback."""
        if not intent:
            intent_str = "general_query"
        elif isinstance(intent, IntentEnum):
            intent_str = intent.value
        else:
            intent_str = str(intent)

        # 1. Try Redis calibrated override (cache:thresholds:{intent})
        if self.redis_service:
            try:
                raw = await self.redis_service.get(f"cache:thresholds:{intent_str}")
                if raw:
                    data = json.loads(raw)
                    if "high" in data and "moderate" in data:
                        return {
                            "high": float(data["high"]),
                            "moderate": float(data["moderate"]),
                        }
            except Exception:
                logger.debug(
                    "Failed to read calibrated thresholds from Redis for %s; using config defaults",
                    intent_str,
                    exc_info=True,
                )

        # 2. Fallback to CacheConfidenceEvaluator defaults (in-memory override -> config)
        return CacheConfidenceEvaluator.get_thresholds(intent_str)

    async def evaluate_semantic_cache(
        self, request: ChatCompletionRequest, force: bool = False
    ) -> dict:
        if request.has_non_text_content:
            # Text embeddings cannot represent images/documents. Only exact
            # lookups (whose keys include a content-parts digest) are safe.
            logger.debug("Skipping semantic cache for a non-text request")
            return {}
        prompt_text, system_prompt, user_prompt = self._prepare_prompts(request)
        logger.debug(f"User prompt: {user_prompt}")

        exact_hash = self._generate_cache_key(request)
        tenant_id = request.tenant_id
        user_id = request.user_id
        session_id = request.session_id
        conversation_id = request.conversation_id
        service_name = request.service_name or config.DEFAULT_LLM_SERVICE

        # Set embedding model name based on the embedding service
        embedding_model_name = (
            self.embedding_service.model_name if self.embedding_service else "unknown"
        )
        # Pipeline component versions (config-driven)
        embedding_version = EMBEDDING_VERSION
        cache_key_version = CACHE_KEY_VERSION
        prompt_version = PROMPT_VERSION
        now = int(time.time())

        semantic_start = time.perf_counter()
        breakdown: dict[str, float] = {}
        result: dict[str, Any] = {
            "response": None,
            "cache_info": None,
            "miss_cache_info": None,
            "intent": None,
            "time_sensitivity": 0.0,
            "matches": [],
            "eligible_matches": [],
            "latency_breakdown": breakdown,
            "embeddings": None,
        }

        use_qdrant_semantic_matching = config.cache_layer_enabled("qdrant_semantic")
        if use_qdrant_semantic_matching is False and not force:
            logger.info(
                "Qdrant semantic matching is disabled, skipping semantic search"
            )
            return result

        if not self.llm_cache_service:
            logger.info(
                "Qdrant cache service is not available, skipping semantic search"
            )
            return result

        if not self.embedding_service:
            logger.info("Embedding service is not available, skipping semantic search")
            return result

        if request.tools:
            logger.info(
                "Request contains tools/function declarations; bypassing semantic cache to ensure deterministic tool execution"
            )
            return result

        intent = None
        time_sensitivity = 0.0
        core_operation = None
        core_subject = None
        subject_modifier = None
        action_modifier = None

        try:
            breakdown["intent_classify_ms"] = 0.0

            t_emb_start = time.perf_counter()
            prompt_vector, _ = await self._get_embeddings(
                prompt_text, False, EMBEDDING_QUERY_PREFIX
            )
            system_vector, system_sparse = await self._get_embeddings(
                system_prompt, True, EMBEDDING_QUERY_PREFIX
            )
            user_vector, user_sparse = await self._get_embeddings(
                user_prompt, True, EMBEDDING_QUERY_PREFIX
            )
            t_emb_end = time.perf_counter()
            breakdown["embedding_gen_ms"] = round((t_emb_end - t_emb_start) * 1000, 2)

            result["embeddings"] = {
                "prompt_vector": prompt_vector,
                "prompt_sparse": None,
                "system_vector": system_vector,
                "system_sparse": system_sparse,
                "user_vector": user_vector,
                "user_sparse": user_sparse,
            }

            must_conditions = [
                CacheFieldMatch(key="prompt_version", value=prompt_version),
                CacheFieldMatch(key="model", value=request.model),
                CacheFieldMatch(key="embedding_model", value=embedding_model_name),
                CacheFieldMatch(key="embedding_version", value=embedding_version),
                CacheFieldMatch(key="cacheable", value=True),
                CacheFieldMatch(key="cache_key_version", value=cache_key_version),
                CacheFieldRange(key="expires_at", gte=now),
            ]

            if request.response_format:
                rf_str = json.dumps(request.response_format, sort_keys=True)
                rf_hash = hashlib.sha256(rf_str.encode()).hexdigest()
                must_conditions.append(
                    CacheFieldMatch(key="response_format_hash", value=rf_hash)
                )
            else:
                must_conditions.append(CacheFieldEmpty(key="response_format_hash"))

            if request.stop:
                stop_str = json.dumps(request.stop, sort_keys=True)
                stop_hash = hashlib.sha256(stop_str.encode()).hexdigest()
                must_conditions.append(
                    CacheFieldMatch(key="stop_hash", value=stop_hash)
                )
            else:
                must_conditions.append(CacheFieldEmpty(key="stop_hash"))

            if request.max_tokens is not None:
                must_conditions.append(
                    CacheFieldRange(key="completion_tokens", lte=request.max_tokens)
                )

            should_conditions = [
                CacheFieldMatch(key="scope", value=CacheScope.GLOBAL.value)
            ]

            if tenant_id:
                should_conditions.append(
                    CacheFilter(
                        must=(
                            CacheFieldMatch(key="scope", value=CacheScope.TENANT.value),
                            CacheFieldMatch(key="tenant_id", value=tenant_id),
                        )
                    )
                )
            if user_id:
                should_conditions.append(
                    CacheFilter(
                        must=(
                            CacheFieldMatch(key="scope", value=CacheScope.USER.value),
                            CacheFieldMatch(key="user_id", value=user_id),
                        )
                    )
                )
            if session_id:
                should_conditions.append(
                    CacheFilter(
                        must=(
                            CacheFieldMatch(
                                key="scope", value=CacheScope.SESSION.value
                            ),
                            CacheFieldMatch(key="session_id", value=session_id),
                        )
                    )
                )
            if conversation_id:
                should_conditions.append(
                    CacheFilter(
                        must=(
                            CacheFieldMatch(
                                key="scope",
                                value=CacheScope.CONVERSATION.value,
                            ),
                            CacheFieldMatch(
                                key="conversation_id", value=conversation_id
                            ),
                        )
                    )
                )

            query_filter = CacheFilter(
                must=tuple(must_conditions),
                should=tuple(should_conditions),
            )

            if prompt_vector:
                t_dense_start = time.perf_counter()
                dense_matches = await asyncio.to_thread(
                    self.llm_cache_service.query_points_dense,
                    vector=prompt_vector,
                    using="prompt_embedding",
                    query_filter=query_filter,
                    limit=1,
                )
                t_dense_end = time.perf_counter()
                breakdown["qdrant_dense_ms"] = round(
                    (t_dense_end - t_dense_start) * 1000, 2
                )
                if dense_matches:
                    logger.info(
                        f"Found semantic dense matches for prompt {exact_hash}: {len(dense_matches)}"
                    )
                    for match in dense_matches:
                        logger.info(
                            f"Semantic match ID: {match['id']}, Score: {match['score']}, Prompt: {match['payload'].get('prompt', '')}"
                        )
                    top_dense_match = dense_matches[0]
                    dense_threshold = _backend_numeric_attr(
                        self.llm_cache_service,
                        "dense_high_threshold",
                        config.QDRANT_DENSE_SEARCH_HIGH_THRESHOLD,
                    )
                    if top_dense_match["score"] >= dense_threshold:
                        logger.info(
                            f"Fast path bypass triggered with dense score {top_dense_match['score']}"
                        )
                        matched_score = top_dense_match["score"]
                        top_prompt = top_dense_match["payload"].get("prompt", "")

                        dense_intent = (
                            intent.value
                            if intent
                            else (
                                top_dense_match["payload"].get("intent")
                                or IntentEnum.GENERAL_QUERY.value
                            )
                        )

                        cache_info = {
                            "matched": True,
                            "score": matched_score,
                            "rerank_score": matched_score,
                            "source": "qdrant_fast_path",
                            "cache_hit": True,
                            "point_id": top_dense_match["id"],
                            "intent": dense_intent,
                            "query": prompt_text,
                            "top_1_score": matched_score,
                            "top_1_rerank_score": matched_score,
                            "top_1_prompt": top_prompt,
                            "accepted": True,
                        }

                        if "response" in top_dense_match["payload"]:
                            response = ChatCompletionResponse(
                                **top_dense_match["payload"]["response"]
                            )
                            response.cache_info = cache_info
                            result["response"] = response
                            result["cache_info"] = cache_info

                            use_redis_exact_matching = config.cache_layer_enabled(
                                "redis"
                            )
                            if use_redis_exact_matching is True:
                                expires_at = top_dense_match["payload"].get(
                                    "expires_at"
                                )
                                ttl = (
                                    max(0, expires_at - int(time.time()))
                                    if expires_at
                                    else config.DEFAULT_CACHE_TTL_SECONDS
                                )
                                await self._save_to_redis_cache(
                                    exact_hash=exact_hash,
                                    response=response,
                                    log_message="Saving Qdrant fast path matched response in Redis",
                                    ttl=ttl,
                                    save_to_redis=use_redis_exact_matching,
                                    point_id=top_dense_match["id"],
                                    tenant_id=request.tenant_id,
                                )
                        return result

            t_rrf_start = time.perf_counter()
            search_limit = int(
                _backend_numeric_attr(
                    self.llm_cache_service,
                    "search_limit",
                    config.QDRANT_SEARCH_LIMIT,
                )
            )
            matches = await asyncio.to_thread(
                self.llm_cache_service.query_points_rrf,
                system_prompt_vector=system_vector,
                system_prompt_sparse=system_sparse,
                system_prompt_text=system_prompt,
                user_prompt_vector=user_vector,
                user_prompt_sparse=user_sparse,
                user_prompt_text=user_prompt,
                filter_payload=None,
                query_filter=query_filter,
                limit=search_limit,
            )
            t_rrf_end = time.perf_counter()
            breakdown["qdrant_rrf_ms"] = round((t_rrf_end - t_rrf_start) * 1000, 2)

            # Lowered threshold to retrieve a wider pool of candidates for the Reranker
            if matches:
                logger.info(
                    f"Found semantic rrf matches for prompt {exact_hash}: {len(matches)}"
                )
                result["matches"] = matches
                for match in matches:
                    logger.info(
                        f"Semantic match ID: {match['id']}, Score: {match['score']}, Prompt: {match['payload'].get('prompt', '')}"
                    )
                semantic_threshold = _backend_numeric_attr(
                    self.llm_cache_service,
                    "semantic_candidate_threshold",
                    config.QDRANT_SPARSE_SEARCH_HIGH_THRESHOLD,
                )
                eligible_matches = [
                    match for match in matches if match["score"] >= semantic_threshold
                ]
                result["eligible_matches"] = eligible_matches

                if eligible_matches:
                    if not self.intent_classifier_service or not self.reranker_service:
                        logger.info(
                            "Intent classifier or reranker service is not available; skipping semantic reranking"
                        )
                        return result

                    t_intent_start = time.perf_counter()
                    intent_result = (
                        await self.intent_classifier_service.classify_intent(request)
                    )
                    t_intent_end = time.perf_counter()
                    breakdown["intent_classify_ms"] = round(
                        (t_intent_end - t_intent_start) * 1000, 2
                    )
                    if not intent_result:
                        logger.warning(
                            "Intent classification unavailable or timed out. Degrading to semantic cache miss."
                        )
                        return result

                    intent = intent_result.intent
                    time_sensitivity = intent_result.time_sensitivity
                    core_operation = intent_result.core_operation
                    core_subject = intent_result.core_subject
                    subject_modifier = intent_result.subject_modifier
                    action_modifier = intent_result.action_modifier
                    result["intent"] = intent
                    result["time_sensitivity"] = time_sensitivity
                    result["core_operation"] = core_operation
                    result["core_subject"] = core_subject
                    result["subject_modifier"] = subject_modifier
                    result["action_modifier"] = action_modifier

                    logger.info(
                        f"""Classified intent for prompt {exact_hash}: {intent.value} (Time Sensitivity: {time_sensitivity})
                        (Core Operation: {core_operation}) (Core Subject: {core_subject})
                        (Subject Modifier: {subject_modifier}) (Action Modifier: {action_modifier})"""
                    )

                    request_entities = (
                        self.entity_extractor_service.get_qdrant_entity_tags(
                            user_prompt
                        )
                        if self.entity_extractor_service
                        else []
                    )

                    t_rerank_start = time.perf_counter()
                    matches_reranked = await asyncio.to_thread(
                        self.reranker_service.rerank,
                        query=prompt_text,
                        candidates=eligible_matches,
                        request_model=request.model,
                        request_service=service_name,
                        request_intent=intent.value,
                        request_temperature=request.temperature,
                        request_entities=request_entities,
                        request_core_operation=core_operation,
                        request_core_subject=core_subject,
                        request_subject_modifier=subject_modifier,
                        request_action_modifier=action_modifier,
                        user_query=user_prompt,
                        system_query=system_prompt,
                    )
                    t_rerank_end = time.perf_counter()
                    breakdown["rerank_ms"] = round(
                        (t_rerank_end - t_rerank_start) * 1000, 2
                    )

                    if not matches_reranked:
                        logger.info(
                            "No matches found after reranking. Skipping cache storage."
                        )
                        return result

                    top_match = matches_reranked[0]
                    matched_score = top_match["score"]
                    rerank_score = top_match.get("rerank_score", 0.0)

                    logger.info(
                        f"Reranked top match: {top_match['id']} with final rank score {rerank_score}"
                    )

                    # Semantic constraints
                    top_prompt = top_match["payload"].get("prompt", "")

                    # Resolve active intent thresholds (with Redis override check)
                    intent_thresholds = await self.get_intent_thresholds(intent)

                    # Evaluate if the cache should be accepted based on the dynamic confidence formula
                    is_accepted = CacheConfidenceEvaluator.evaluate(
                        rerank_score=rerank_score,
                        request_temperature=request.temperature,
                        request_intent=intent.value,
                        thresholds=intent_thresholds,
                    )
                    logger.info(
                        f"Cache confidence evaluation: {is_accepted} (thresholds: {intent_thresholds})"
                    )

                    base_cache_info = {
                        "query": prompt_text,
                        "top_1_score": matched_score,
                        "top_1_rerank_score": rerank_score,
                        "top_1_prompt": top_prompt,
                        "accepted": is_accepted,
                        "thresholds_used": intent_thresholds,
                        "score_breakdown": top_match.get("score_breakdown"),
                    }
                    if len(matches_reranked) > 1:
                        base_cache_info["top_2_score"] = matches_reranked[1]["score"]
                        base_cache_info["top_2_rerank_score"] = matches_reranked[1].get(
                            "rerank_score", 0.0
                        )
                        base_cache_info["top_2_prompt"] = matches_reranked[1][
                            "payload"
                        ].get("prompt", "")
                    if len(matches_reranked) > 2:
                        base_cache_info["top_3_score"] = matches_reranked[2]["score"]
                        base_cache_info["top_3_rerank_score"] = matches_reranked[2].get(
                            "rerank_score", 0.0
                        )
                        base_cache_info["top_3_prompt"] = matches_reranked[2][
                            "payload"
                        ].get("prompt", "")

                    if is_accepted and "response" in top_match["payload"]:
                        response = ChatCompletionResponse(
                            **top_match["payload"]["response"]
                        )
                        if is_mock_response(response):
                            logger.warning(
                                "Stale mock response found in Qdrant semantic search candidate. Treating as cache miss."
                            )
                            result["miss_cache_info"] = base_cache_info
                        else:
                            logger.info(
                                f"Serving response from vector semantic search query with threshold {semantic_threshold}, score {matched_score}, rerank_score {rerank_score}."
                            )
                            cache_info = {
                                "matched": True,
                                "score": matched_score,
                                "rerank_score": rerank_score,
                                "source": "qdrant_semantic_path",
                                "cache_hit": is_accepted,
                                "point_id": top_match["id"],
                                "intent": intent.value,
                                **base_cache_info,
                            }
                            response.cache_info = cache_info

                            # Cache semantic match (even without a hit, to avoid future full re-reranks)
                            ttl = self.intent_classifier_service.calculate_ttl(
                                intent, time_sensitivity
                            )
                            use_redis_exact_matching = config.cache_layer_enabled(
                                "redis"
                            )
                            if use_redis_exact_matching is True:
                                await self._save_to_redis_cache(
                                    exact_hash=exact_hash,
                                    response=response,
                                    log_message="Saving Qdrant semantic search query matched response in Redis",
                                    ttl=ttl,
                                    save_to_redis=use_redis_exact_matching,
                                    point_id=top_match["id"],
                                    tenant_id=request.tenant_id,
                                )

                            result["response"] = response
                            result["cache_info"] = cache_info
                    else:
                        result["miss_cache_info"] = base_cache_info

                return result
            return result
        except InferenceUnavailable as exc:
            # The embedding/model engine is down. That is a cache-layer failure,
            # not a request failure: fall through to the provider exactly as a
            # cache miss would, and record a precise degradation reason instead
            # of reporting it as a Qdrant error.
            logger.warning(
                "inference platform unavailable; skipping semantic cache: %s", exc
            )
            mark_cache_degraded("inference_unavailable")
            return result
        except Exception:
            logger.exception("Qdrant Database read error")
            mark_cache_degraded("qdrant_semantic_read_failed")
            return result
        finally:
            semantic_end = time.perf_counter()
            breakdown["cache_lookup_total_ms"] = round(
                (semantic_end - semantic_start) * 1000, 2
            )

    async def save_to_qdrant_cache(
        self,
        request: ChatCompletionRequest,
        response: ChatCompletionResponse,
        intent: IntentEnum | None = None,
        time_sensitivity: float = 0.0,
        core_operation: str | None = None,
        core_subject: str | None = None,
        subject_modifier: str | None = None,
        action_modifier: str | None = None,
        service_name: str | None = None,
        model: str | None = None,
        save_to_qdrant: bool = False,
        embeddings: dict[str, Any] | None = None,
        force: bool = False,
    ) -> tuple[str | None, int | None]:
        if save_to_qdrant is False and not force:
            return None, None

        if not self.llm_cache_service:
            return None, None

        if is_mock_response(response):
            logger.warning("Skipping Qdrant cache save for mock response")
            return None, None

        prompt_text, system_prompt, user_prompt = self._prepare_prompts(request)
        exact_hash = self._generate_cache_key(request)
        tenant_id = request.tenant_id
        user_id = request.user_id
        session_id = request.session_id
        conversation_id = request.conversation_id
        effective_service_name = (
            service_name or request.service_name or config.DEFAULT_LLM_SERVICE
        )
        effective_model = model or (
            response.model if response and response.model else request.model
        )

        embedding_model_name = (
            self.embedding_service.model_name if self.embedding_service else "unknown"
        )
        embedding_version = EMBEDDING_VERSION
        cache_key_version = CACHE_KEY_VERSION

        # Set created_at and expires_at timestamps for the cache entry
        now = int(time.time())
        created_at = now
        # Set expiration to 1 day in the future (can be dynamic later based on intent/entities)
        expires_at = now + config.DEFAULT_CACHE_TTL_SECONDS

        response_dump = response.model_dump(exclude={"cache_info"})

        try:
            # Reuse pre-computed embeddings if available and prefixes match
            if embeddings and EMBEDDING_QUERY_PREFIX == EMBEDDING_DOCUMENT_PREFIX:
                logger.info("Reusing pre-computed embeddings for Qdrant cache storage")
                system_vec = embeddings.get("system_vector")
                system_sparse = embeddings.get("system_sparse")
                user_vec = embeddings.get("user_vector")
                user_sparse = embeddings.get("user_sparse")
                prompt_vec = embeddings.get("prompt_vector")
                prompt_sparse = embeddings.get("prompt_sparse")
            else:
                system_vec, system_sparse = None, None
                user_vec, user_sparse = None, None
                prompt_vec, prompt_sparse = None, None

            if system_vec is None and system_prompt:
                system_vec, system_sparse = await self._get_embeddings(
                    system_prompt, True, EMBEDDING_DOCUMENT_PREFIX
                )
            if user_vec is None and user_prompt:
                user_vec, user_sparse = await self._get_embeddings(
                    user_prompt, True, EMBEDDING_DOCUMENT_PREFIX
                )
            if prompt_vec is None and prompt_text:
                prompt_vec, prompt_sparse = await self._get_embeddings(
                    prompt_text, False, EMBEDDING_DOCUMENT_PREFIX
                )
            logger.info("Embeddings ready for Qdrant cache storage")

            if intent is None:
                intent_result = (
                    await self.intent_classifier_service.classify_intent(request)
                    if self.intent_classifier_service
                    else None
                )
                if intent_result:
                    intent = intent_result.intent
                    time_sensitivity = intent_result.time_sensitivity
                    core_operation = intent_result.core_operation
                    core_subject = intent_result.core_subject
                    subject_modifier = intent_result.subject_modifier
                    action_modifier = intent_result.action_modifier
                    logger.info(
                        f"""Classified intent for prompt {exact_hash}: {intent.value} (Time Sensitivity: {time_sensitivity})
                        (Core Operation: {core_operation}) (Core Subject: {core_subject})
                        (Subject Modifier: {subject_modifier}) (Action Modifier: {action_modifier})"""
                    )
                else:
                    intent = IntentEnum.GENERAL_QUERY
                    time_sensitivity = 0.0
                    core_operation = ""
                    core_subject = ""
                    subject_modifier = None
                    action_modifier = None
                    logger.warning(
                        f"Intent classification unavailable for prompt {exact_hash}. Falling back to default intent {intent.value}."
                    )

            if self.entity_extractor_service:
                entities, max_scope_enum = (
                    self.entity_extractor_service.get_tags_and_max_scope(
                        user_prompt or prompt_text
                    )
                )
                max_scope = max_scope_enum.value
            else:
                entities = []
                max_scope = CacheScope.GLOBAL.value

            actual_scope = CacheScope.GLOBAL.value
            if request.conversation_id:
                actual_scope = CacheScope.CONVERSATION.value
            elif request.session_id:
                actual_scope = CacheScope.SESSION.value
            elif request.user_id:
                actual_scope = CacheScope.USER.value
            elif request.tenant_id:
                actual_scope = CacheScope.TENANT.value

            if SCOPE_HIERARCHY[actual_scope] > SCOPE_HIERARCHY[max_scope]:
                actual_scope = max_scope

            base_ttl = (
                self.intent_classifier_service.calculate_ttl(intent, time_sensitivity)
                if self.intent_classifier_service
                else config.DEFAULT_CACHE_TTL_SECONDS
            )
            cacheable = True
            ttl = base_ttl
            if base_ttl is None:
                expires_at = now + CACHE_NEGATIVE_TTL_OFFSET
                cacheable = False

            # Value-aware retention: a slow, expensive answer is worth
            # keeping longer than a cheap one, and the score is what the
            # eviction sweep orders by.
            usage = response.usage
            prompt_tokens = (usage.prompt_tokens or 0) if usage else 0
            completion_tokens = (usage.completion_tokens or 0) if usage else 0
            token_count = prompt_tokens + completion_tokens
            provider_cost = estimate_provider_cost(
                effective_service_name,
                effective_model,
                prompt_tokens,
                completion_tokens,
            )
            provider_ms = (
                (response.cache_info or {}).get("latency_breakdown") or {}
            ).get("provider_ms")
            latency_ms = int(round(provider_ms)) if provider_ms else 0
            if request.cache_ttl is not None:
                ttl = request.cache_ttl
                cacheable = ttl > 0
                expires_at = now + ttl
            elif base_ttl is not None:
                if config.CACHE_RETENTION_ENABLED:
                    ttl = calculate_ttl_seconds(
                        base_ttl,
                        provider_cost,
                        latency_ms,
                        max_ttl_seconds=config.CACHE_RETENTION_MAX_TTL_SECONDS,
                    )
                expires_at = now + ttl
            retention_value = compute_retention_value(
                provider_cost, latency_ms, token_count
            )

            metadata = {
                "prompt_version": PROMPT_VERSION,
                "intent_prompt_version": INTENT_PROMPT_VERSION,
                "sparse_embedding_version": SPARSE_EMBEDDING_VERSION,
                "reranker_version": RERANKER_VERSION,
                "judge_prompt_version": JUDGE_PROMPT_VERSION,
                "temperature": request.temperature,
                "subject_modifier": subject_modifier,
                "action_modifier": action_modifier,
            }
            if request.response_format:
                rf_str = json.dumps(request.response_format, sort_keys=True)
                metadata["response_format_hash"] = hashlib.sha256(
                    rf_str.encode()
                ).hexdigest()

            if request.stop:
                stop_str = json.dumps(request.stop, sort_keys=True)
                metadata["stop_hash"] = hashlib.sha256(stop_str.encode()).hexdigest()

            if response.usage and response.usage.completion_tokens:
                metadata["completion_tokens"] = response.usage.completion_tokens

            logger.info("Saving generated embedding in Qdrant...")

            point_id = await asyncio.to_thread(
                self.llm_cache_service.upsert,
                prompt=prompt_text,
                response=response_dump,
                system_prompt_vector=system_vec,
                system_prompt_sparse=system_sparse,
                user_prompt_vector=user_vec,
                user_prompt_sparse=user_sparse,
                prompt_vector=prompt_vec,
                prompt_sparse=prompt_sparse,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                exact_hash=exact_hash,
                tenant_id=tenant_id,
                user_id=user_id,
                session_id=session_id,
                conversation_id=conversation_id,
                model=effective_model,
                service_name=effective_service_name,
                scope=actual_scope,
                entities=entities,
                time_sensitivity=time_sensitivity,
                intent=intent.value,
                core_operation=core_operation,
                core_subject=core_subject,
                embedding_model=embedding_model_name,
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
            if point_id is not None:
                logger.info(
                    f"Generated embedding saved successfully in Qdrant for {exact_hash}"
                )
            return point_id, ttl
        except Exception:
            logger.exception("Embedding creation error")
            return None, None

    async def _get_redis_exact_match(
        self, exact_hash: str, service_name: str, force: bool = False
    ) -> ChatCompletionResponse | None:
        with trace_span(SPAN_CACHE_REDIS, {ECHOGATE_EXACT_HASH: exact_hash}) as span:
            use_redis_exact_matching = config.cache_layer_enabled("redis")
            if use_redis_exact_matching is False and not force:
                logger.info("Redis exact matching and semantic matching is disabled")
                return None

            if not self.redis_service:
                return None

            try:
                cached_data = await self.redis_service.get(exact_hash)
            except Exception as e:
                logger.warning(
                    "Redis exact-match lookup failed; degrading to LLM: %s", e
                )
                mark_cache_degraded("redis_read_failed")
                return None
            if cached_data:
                try:
                    data = json.loads(cached_data)
                except Exception:
                    logger.error(
                        f"Failed to parse cached JSON from Redis for {exact_hash}"
                    )
                    return None

                point_id = None
                if (
                    isinstance(data, dict)
                    and "response" in data
                    and isinstance(data["response"], dict)
                ):
                    response = ChatCompletionResponse(**data["response"])
                    point_id = data.get("point_id")
                elif isinstance(data, dict):
                    response = ChatCompletionResponse(**data)
                    point_id = data.get("point_id")
                else:
                    return None

                if is_mock_response(response):
                    logger.warning(
                        f"Found cached mock response in Redis for {exact_hash}. Purging and ignoring."
                    )
                    try:
                        await self.redis_service.delete(exact_hash)
                    except Exception:
                        logger.exception("Failed to purge mock response from Redis")
                    return None

                logger.info(
                    f"Serving response from Redis Cache for {exact_hash} using {service_name} (point_id: {point_id})"
                )
                response.cache_info = {
                    "matched": True,
                    "score": 0.0,
                    "source": "redis",
                    "cache_hit": True,
                    "point_id": point_id,
                }
                if span.is_recording():
                    span.set_attribute(ECHOGATE_CACHE_HIT, True)
                return response
            if span.is_recording():
                span.set_attribute(ECHOGATE_CACHE_HIT, False)
            return None

    async def _get_qdrant_exact_match(
        self,
        exact_hash: str,
        tenant_id: str | None,
        prompt_text: str,
        force: bool = False,
    ) -> tuple[ChatCompletionResponse | None, str | None, int | None]:
        with trace_span(
            SPAN_CACHE_QDRANT_EXACT, {ECHOGATE_EXACT_HASH: exact_hash}
        ) as span:
            use_qdrant_exact_matching = config.cache_layer_enabled("qdrant_exact")
            if use_qdrant_exact_matching is False and not force:
                logger.info("Qdrant exact matching is disabled, skipping exact search")
                return None, None, None

            if not self.llm_cache_service:
                logger.info(
                    "Qdrant cache service is not available, skipping exact search"
                )
                return None, None, None

            cached_payload, point_id = await asyncio.to_thread(
                self.llm_cache_service.search_exact,
                exact_hash=exact_hash,
                tenant_id=tenant_id,
            )
            if cached_payload and "response" in cached_payload:
                response = ChatCompletionResponse(**cached_payload["response"])
                if is_mock_response(response):
                    logger.warning(
                        f"Found cached mock response in Qdrant exact search for {exact_hash}. Ignoring."
                    )
                    return None, None, None

                logger.info(
                    f"Serving response from Qdrant exact search query for {exact_hash}"
                )
                intent = cached_payload.get("intent", IntentEnum.EMPTY.value)
                response.cache_info = {
                    "matched": True,
                    "score": 1.0,
                    "rerank_score": 0.0,
                    "source": "qdrant_exact_path",
                    "cache_hit": True,
                    "point_id": point_id,
                    "intent": intent,
                    "query": prompt_text,
                    "accepted": True,
                }
                expires_at = cached_payload.get("expires_at")
                remaining_ttl = (
                    max(0, expires_at - int(time.time())) if expires_at else None
                )
                if span.is_recording():
                    span.set_attribute(ECHOGATE_CACHE_HIT, True)
                return response, point_id, remaining_ttl
            if span.is_recording():
                span.set_attribute(ECHOGATE_CACHE_HIT, False)
            return None, None, None

    async def _save_to_redis_cache(
        self,
        exact_hash: str,
        response: ChatCompletionResponse,
        log_message: str,
        ttl: int | None = -1,
        save_to_redis: bool = False,
        point_id: str | None = None,
        force: bool = False,
        tenant_id: str | None = None,
    ) -> None:
        if save_to_redis is False and not force:
            return

        if is_mock_response(response):
            logger.warning(
                f"Skipping Redis cache save for mock response for {exact_hash}"
            )
            return

        if ttl is None:
            logger.info(
                f"Skipping Redis cache for {exact_hash} due to time sensitivity (uncacheable)"
            )
            return

        if self.redis_service:
            try:
                logger.info(log_message)
                response_dump = response.model_dump(exclude={"cache_info"})

                resolved_point_id = point_id
                if (
                    not resolved_point_id
                    and hasattr(response, "cache_info")
                    and response.cache_info
                ):
                    resolved_point_id = response.cache_info.get("point_id")

                payload = {
                    "response": response_dump,
                    "point_id": resolved_point_id,
                    "tenant_id": tenant_id,
                }
                pass_ttl = None if ttl == -1 else ttl
                await self.redis_service.set(
                    exact_hash, json.dumps(payload), ttl=pass_ttl
                )
            except Exception:
                # A cache write failure must never surface to the client.
                logger.exception(f"Redis cache save error for {exact_hash}")

    async def _background_save_cache(
        self,
        request: ChatCompletionRequest,
        response: ChatCompletionResponse,
        exact_hash: str,
        service_name: str,
        model: str,
        intent: IntentEnum | None = None,
        time_sensitivity: float = 0.0,
        core_operation: str | None = None,
        core_subject: str | None = None,
        subject_modifier: str | None = None,
        action_modifier: str | None = None,
        embeddings: dict[str, Any] | None = None,
        force: bool = False,
    ) -> bool:
        """Persist a response to the Qdrant and Redis cache layers.

        ``force`` is used by the shadow pipeline, which writes every layer
        regardless of the serving-path flags so the corpus is warm by the time
        the cache is switched on.

        Returns ``True`` when the write completed without raising. Callers on
        the serving path ignore the result; the admin warmup endpoint counts it.
        """
        try:
            if getattr(request, "disable_log", False):
                return False
            point_id = None
            ttl = None
            use_qdrant_exact_matching = (
                config.cache_layer_enabled("qdrant_exact") or force
            )
            if use_qdrant_exact_matching:
                point_id, ttl = await self.save_to_qdrant_cache(
                    request=request,
                    response=response,
                    intent=intent,
                    time_sensitivity=time_sensitivity,
                    core_operation=core_operation,
                    core_subject=core_subject,
                    subject_modifier=subject_modifier,
                    action_modifier=action_modifier,
                    service_name=service_name,
                    model=model,
                    save_to_qdrant=use_qdrant_exact_matching,
                    embeddings=embeddings,
                )
            use_redis_exact_matching = config.cache_layer_enabled("redis") or force
            if use_redis_exact_matching:
                redis_ttl = (
                    request.cache_ttl
                    if request.cache_ttl is not None
                    else (ttl or config.REDIS_TTL)
                )
                if redis_ttl > 0:
                    await self._save_to_redis_cache(
                        exact_hash,
                        response,
                        "Saving LLM generated response in Redis",
                        ttl=redis_ttl,
                        save_to_redis=use_redis_exact_matching,
                        point_id=point_id,
                        tenant_id=request.tenant_id,
                    )
            logger.info(
                f"Background cache write completed successfully for {exact_hash} (point_id: {point_id})"
            )
            return True
        except Exception:
            logger.exception(f"Background cache write failed for {exact_hash}")
            return False

    def _should_run_shadow_evaluation(
        self,
        response: ChatCompletionResponse | None,
        request: ChatCompletionRequest | None = None,
    ) -> bool:
        """Whether this request should be replayed through the cache pipeline."""
        if request is not None and getattr(request, "disable_log", False):
            return False
        if config.CACHE_MODE != "shadow" or not self.shadow_cache_service:
            return False
        if response is None or not response.choices or is_mock_response(response):
            return False
        if (response.cache_info or {}).get("overflowed"):
            # A truncated stream is not the answer that would have been cached.
            return False
        sample_rate = config.SHADOW_SAMPLE_RATE
        return sample_rate >= 1.0 or random.random() < sample_rate

    @staticmethod
    async def _await_gateway_log_id(
        gateway_log_task: asyncio.Task[int | None] | None,
    ) -> int | None:
        """Wait for the sibling trace-log task so the shadow row can link to it."""
        if gateway_log_task is None:
            return None
        try:
            return await gateway_log_task
        except Exception:
            return None

    @staticmethod
    def _response_text(response: ChatCompletionResponse | None) -> str | None:
        """The user-visible answer text, including tool calls when present."""
        if not response or not response.choices:
            return None
        message = response.choices[0].message
        if message is None:
            return None
        if message.content:
            return message.content
        if message.tool_calls:
            return json.dumps([tc.model_dump() for tc in message.tool_calls])
        return None

    async def _background_shadow_evaluate(
        self,
        request: ChatCompletionRequest,
        response: ChatCompletionResponse,
        exact_hash: str,
        service_name: str,
        model: str,
        gateway_log_task: asyncio.Task[int | None] | None = None,
    ) -> None:
        """Replay the cache pipeline for a request that was served by a provider.

        Order matters: the lookup runs first and the write second, otherwise this
        request's own freshly written entry would be the match it reports. Every
        failure is swallowed — this task observes traffic and must never affect
        it.
        """
        if getattr(request, "disable_log", False) or not self.shadow_cache_service:
            return

        try:
            request_id = await self._await_gateway_log_id(gateway_log_task)
            prompt_text, _, user_prompt = self._prepare_prompts(request)

            lookup_start = time.perf_counter()
            breakdown: dict[str, Any] = {}
            semantic_result: dict[str, Any] = {}
            cached_response: ChatCompletionResponse | None = None
            match_type = ShadowMatchType.MISS
            point_id: str | None = None

            t_redis = time.perf_counter()
            cached_response = await self._get_redis_exact_match(
                exact_hash, service_name, force=True
            )
            breakdown["redis_exact_ms"] = round(
                (time.perf_counter() - t_redis) * 1000, 2
            )

            if cached_response:
                match_type = ShadowMatchType.REDIS_EXACT
                point_id = (cached_response.cache_info or {}).get("point_id")
            else:
                t_qdrant = time.perf_counter()
                (
                    cached_response,
                    point_id,
                    _remaining_ttl,
                ) = await self._get_qdrant_exact_match(
                    exact_hash, request.tenant_id, prompt_text, force=True
                )
                breakdown["qdrant_exact_ms"] = round(
                    (time.perf_counter() - t_qdrant) * 1000, 2
                )
                if cached_response:
                    match_type = ShadowMatchType.QDRANT_EXACT
                else:
                    semantic_result = await self.evaluate_semantic_cache(
                        request, force=True
                    )
                    breakdown.update(semantic_result.get("latency_breakdown") or {})
                    cached_response = semantic_result.get("response")
                    if cached_response:
                        source = (cached_response.cache_info or {}).get("source")
                        match_type = (
                            ShadowMatchType.QDRANT_FAST
                            if source == "qdrant_fast_path"
                            else ShadowMatchType.QDRANT_SEMANTIC
                        )
                        point_id = (cached_response.cache_info or {}).get("point_id")

            lookup_ms = round((time.perf_counter() - lookup_start) * 1000, 2)
            breakdown["cache_lookup_total_ms"] = lookup_ms

            cache_info = (
                dict(cached_response.cache_info or {}) if cached_response else {}
            )
            intent_value = cache_info.get("intent") or getattr(
                semantic_result.get("intent"), "value", None
            )
            if self.entity_extractor_service:
                entities, _max_scope = (
                    self.entity_extractor_service.get_tags_and_max_scope(
                        user_prompt or prompt_text
                    )
                )
            else:
                entities = []
            cached_text = self._response_text(cached_response)
            actual_text = self._response_text(response)
            would_have_hit = cached_response is not None
            provider_ms = (
                ((response.cache_info or {}).get("latency_breakdown") or {}).get(
                    "provider_ms"
                )
                if response.cache_info
                else None
            )

            # Build the corpus for activation: write every layer regardless of the
            # serving-path flags, now that the lookup has been recorded.
            await self._background_save_cache(
                request=request,
                response=response,
                exact_hash=exact_hash,
                service_name=service_name,
                model=model,
                intent=semantic_result.get("intent"),
                time_sensitivity=semantic_result.get("time_sensitivity", 0.0) or 0.0,
                core_operation=semantic_result.get("core_operation"),
                core_subject=semantic_result.get("core_subject"),
                subject_modifier=semantic_result.get("subject_modifier"),
                action_modifier=semantic_result.get("action_modifier"),
                embeddings=semantic_result.get("embeddings"),
                force=True,
            )

            is_equivalent: bool | None = None
            if would_have_hit and cached_text and actual_text:
                if cached_text.strip() == actual_text.strip():
                    is_equivalent = True
                elif config.SHADOW_JUDGE_ENABLED and self.judge_service:
                    is_equivalent = await self.judge_service.evaluate_equivalence(
                        query_text=prompt_text,
                        cached_response=cached_text,
                        actual_response=actual_text,
                    )

            projected_latency_saved_ms = None
            if would_have_hit and provider_ms is not None:
                projected_latency_saved_ms = max(0, int(round(provider_ms - lookup_ms)))

            rerank_score = cache_info.get("rerank_score")
            if rerank_score is None:
                rerank_score = cache_info.get("top_1_rerank_score")

            evaluation = ShadowCacheEvaluationCreate(
                request_id=request_id,
                exact_hash=exact_hash,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                model=model,
                provider=service_name,
                would_have_hit=would_have_hit,
                match_type=match_type,
                point_id=point_id,
                match_score=cache_info.get("score"),
                rerank_score=rerank_score,
                score_breakdown=cache_info.get("score_breakdown"),
                cached_response_text=cached_text,
                actual_response_text=actual_text,
                is_equivalent=is_equivalent,
                intent=intent_value,
                entities=entities or None,
                latency_breakdown=breakdown,
                provider_latency_ms=(
                    int(provider_ms) if provider_ms is not None else None
                ),
                cache_lookup_latency_ms=int(lookup_ms),
                projected_latency_saved_ms=projected_latency_saved_ms,
            )
            await asyncio.to_thread(
                self.shadow_cache_service.log_evaluation, evaluation
            )
            logger.info(
                "Shadow evaluation for %s: match_type=%s would_have_hit=%s "
                "equivalent=%s cache_lookup_ms=%.2f",
                exact_hash,
                match_type.value,
                would_have_hit,
                is_equivalent,
                lookup_ms,
            )
        except Exception:
            logger.exception("Shadow cache evaluation failed for %s", exact_hash)

    def _should_run_cache_audit(
        self,
        response: ChatCompletionResponse | None,
        request: ChatCompletionRequest | None = None,
    ) -> bool:
        """Whether a served semantic-cache hit should be asynchronously audited.

        Applies only in CACHE_MODE=active when a response was served as a cache hit
        from either qdrant_semantic_path or qdrant_fast_path. A low sample rate
        (p ≈ 0.02) provides an unbiased ground truth comparison out of band.
        """
        if request is not None and getattr(request, "disable_log", False):
            return False
        if not config.CACHE_AUDIT_ENABLED or config.CACHE_MODE != "active":
            return False
        if not self.cache_audit_service:
            return False
        if response is None or not response.choices or is_mock_response(response):
            return False
        cache_info = response.cache_info or {}
        if not cache_info.get("cache_hit"):
            return False
        source = cache_info.get("source")
        if source not in ("qdrant_semantic_path", "qdrant_fast_path"):
            return False
        sample_rate = config.CACHE_AUDIT_SAMPLE_RATE
        return sample_rate >= 1.0 or random.random() < sample_rate

    async def _background_cache_audit(
        self,
        request: ChatCompletionRequest,
        cached_response: ChatCompletionResponse,
        exact_hash: str,
        service_name: str,
        model: str,
        gateway_log_task: asyncio.Task[int | None] | None = None,
        api_key: str | None = None,
    ) -> None:
        """Asynchronously audit a served semantic cache hit against a fresh provider completion.

        Runs completely out-of-band so client serving latency is untouched.
        (1) Requests a fresh completion from the provider for the same prompt.
        (2) Dispatches cached-vs-fresh to the judge to determine semantic equivalence.
        (3) If judged non-equivalent (kill switch), immediately evicts the Qdrant point
            and Redis key to purge the stale or false-positive entry.
        (4) Persists the audit comparison to the cache_evaluations table.
        """
        if getattr(request, "disable_log", False) or not self.cache_audit_service:
            return

        try:
            request_id = await self._await_gateway_log_id(gateway_log_task)
            prompt_text, _, _ = self._prepare_prompts(request)
            cached_text = self._response_text(cached_response)
            if not cached_text:
                return

            cache_info = dict(cached_response.cache_info or {})
            point_id = cache_info.get("point_id")
            match_type = cache_info.get("source") or "qdrant_semantic_path"
            intent_val = cache_info.get("intent")
            vector_similarity = cache_info.get("score")
            rerank_score = cache_info.get("rerank_score")
            if rerank_score is None:
                rerank_score = cache_info.get("top_1_rerank_score")

            cached_latency_ms = None
            if "latency_breakdown" in cache_info:
                cached_latency_ms = cache_info["latency_breakdown"].get(
                    "cache_lookup_total_ms"
                )

            # 1. Fresh completion from provider (ensure non-streaming completion)
            t_provider_start = time.perf_counter()
            audit_request = request.model_copy(deep=True)
            audit_request.stream = False

            try:
                (
                    fresh_response,
                    fresh_service,
                    fresh_model,
                ) = await self._call_provider_with_retry(
                    request=audit_request,
                    service_name=service_name,
                    max_retries=config.LLM_MAX_RETRIES,
                    timeout_seconds=config.LLM_PROVIDER_TIMEOUT_SECONDS,
                    fallback_service=config.FALLBACK_LLM_SERVICE,
                    fallback_model=config.FALLBACK_LLM_MODEL,
                    api_key=api_key,
                    exact_hash=exact_hash,
                    provider_api_key=(
                        getattr(request, "_byok_credential", None).secret
                        if getattr(request, "_byok_credential", None)
                        else None
                    ),
                    credential=getattr(request, "_byok_credential", None),
                )
            except Exception:
                logger.warning(
                    "Cache audit failed to obtain fresh provider completion for exact_hash=%s",
                    exact_hash,
                    exc_info=True,
                )
                emit_audit_failed(
                    exact_hash=exact_hash,
                    tenant_id=request.tenant_id,
                    model=model,
                    match_type=match_type,
                    reason="fresh_completion_failed",
                )
                return

            fresh_provider_ms = round(
                (time.perf_counter() - t_provider_start) * 1000, 2
            )
            fresh_text = self._response_text(fresh_response)
            if not fresh_text:
                logger.warning(
                    "Cache audit: fresh response content was empty for exact_hash=%s",
                    exact_hash,
                )
                return

            # 2. Comparative equivalence check
            is_equivalent: bool | None = None
            if cached_text.strip() == fresh_text.strip():
                is_equivalent = True
            elif self.judge_service:
                is_equivalent = await self.judge_service.evaluate_equivalence(
                    query_text=prompt_text,
                    cached_response=cached_text,
                    actual_response=fresh_text,
                )

            # 3. Instant eviction (kill switch). Stamp evicted only when every
            # attempted delete succeeds. delete_point returns False on error
            # (it does not raise). RedisService.delete returns None on error;
            # 0 means the key was already absent.
            evicted = False
            if is_equivalent is False and config.CACHE_AUDIT_EVICT_ON_FAILURE:
                logger.warning(
                    "Cache audit detected non-equivalent cache hit (is_equivalent=False) "
                    "for exact_hash=%s point_id=%s. Triggering instant eviction.",
                    exact_hash,
                    point_id,
                )
                qdrant_ok = True
                redis_ok = True
                attempted = False
                if point_id and self.llm_cache_service:
                    attempted = True
                    try:
                        qdrant_ok = bool(
                            await asyncio.to_thread(
                                self.llm_cache_service.delete_point, str(point_id)
                            )
                        )
                    except Exception:
                        qdrant_ok = False
                        logger.exception(
                            "Cache audit failed to evict point %s from Qdrant",
                            point_id,
                        )
                if exact_hash and self.redis_service:
                    attempted = True
                    try:
                        deleted = await self.redis_service.delete(exact_hash)
                        redis_ok = deleted is not None
                    except Exception:
                        redis_ok = False
                        logger.exception(
                            "Cache audit failed to evict key %s from Redis",
                            exact_hash,
                        )
                evicted = attempted and qdrant_ok and redis_ok

            latency_saved_ms = None
            if fresh_provider_ms is not None:
                lookup_cost = (
                    cached_latency_ms if cached_latency_ms is not None else 0.0
                )
                latency_saved_ms = max(0, int(round(fresh_provider_ms - lookup_cost)))

            audit = CacheAuditCreate(
                request_id=request_id,
                exact_hash=exact_hash,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                model=fresh_model or model,
                provider=fresh_service or service_name,
                match_type=match_type,
                query_text=prompt_text,
                cached_answer=cached_text,
                fresh_answer=fresh_text,
                intent=str(intent_val) if intent_val else None,
                vector_similarity=vector_similarity,
                rerank_score=rerank_score,
                is_equivalent=is_equivalent,
                point_id=str(point_id) if point_id else None,
                latency_saved_ms=latency_saved_ms,
                evicted=evicted,
            )

            await asyncio.to_thread(self.cache_audit_service.log_audit, audit)
            logger.info(
                "Cache audit logged for %s: is_equivalent=%s evicted=%s match_type=%s point_id=%s",
                exact_hash,
                is_equivalent,
                evicted,
                match_type,
                point_id,
            )

            # Event bus seam: a judged non-equivalent hit means the cache served
            # a wrong answer, which is the alerting case this event exists for.
            if is_equivalent is False:
                emit_audit_failed(
                    exact_hash=exact_hash,
                    tenant_id=request.tenant_id,
                    model=fresh_model or model,
                    match_type=match_type,
                    rerank_score=None if rerank_score is None else float(rerank_score),
                    vector_similarity=None
                    if vector_similarity is None
                    else float(vector_similarity),
                    evicted=evicted,
                    reason="non_equivalent",
                )
        except Exception:
            logger.exception("Cache audit evaluation failed for %s", exact_hash)
            emit_audit_failed(
                exact_hash=exact_hash,
                tenant_id=request.tenant_id,
                model=model,
                reason="audit_error",
            )

    async def _log_usage(
        self,
        request: ChatCompletionRequest,
        response: ChatCompletionResponse | None,
        service_name: str,
        start_time: float,
        exact_hash: str,
        api_key: str | None = None,
        model: str | None = None,
        is_success: bool = True,
        status_code: int = 200,
        error_message: str | None = None,
    ) -> None:
        # BYOK calls do not consume the operator's quota, but they are still
        # metered. The credential is attached to the request by generate_*.
        byok_credential = getattr(request, "_byok_credential", None)
        try:
            total_tokens = (
                response.usage.total_tokens
                if response and response.usage and response.usage.total_tokens
                else 0
            )
            effective_model = model or (
                response.model if response and response.model else request.model
            )

            # Zero-Retention Mode: keep TPM quota accounting while skipping all
            # PostgreSQL usage persistence and operational cache-miss events.
            if getattr(request, "disable_log", False):
                if (
                    self.llm_quota_service
                    and api_key
                    and total_tokens > 0
                    and is_success
                    and byok_credential is None
                ):
                    try:
                        await self.llm_quota_service.record_tokens(
                            api_key=api_key,
                            total_tokens=total_tokens,
                            provider=service_name,
                            model=effective_model,
                            user_id=request.user_id,
                        )
                    except Exception:
                        logger.exception("Failed to record TPM usage")
                return

            end_time = time.perf_counter()
            latency_ms = int((end_time - start_time) * 1000)
            is_cache_hit = (
                response.cache_info.get("cache_hit", False)
                if response
                and hasattr(response, "cache_info")
                and isinstance(response.cache_info, dict)
                else False
            )

            prompt_text, system_prompt, _ = self._prepare_prompts(request)
            input_text = prompt_text
            output_text = (
                response.choices[0].message.content
                if response
                and response.choices
                and len(response.choices) > 0
                and response.choices[0].message
                else None
            )
            if (
                output_text is None
                and response
                and response.choices
                and len(response.choices) > 0
                and response.choices[0].message
                and response.choices[0].message.tool_calls
            ):
                output_text = json.dumps(
                    [tc.model_dump() for tc in response.choices[0].message.tool_calls]
                )
            prompt_tokens = (
                response.usage.prompt_tokens
                if response and response.usage and response.usage.prompt_tokens
                else 0
            )
            completion_tokens = (
                response.usage.completion_tokens
                if response and response.usage and response.usage.completion_tokens
                else 0
            )

            # Gateway (semantic) cache accounting stays on the original
            # columns; provider-native prompt cache is tracked separately so
            # the two are never conflated.
            cache_read_tokens = total_tokens if is_cache_hit else 0
            cache_creation_tokens = 0 if is_cache_hit else total_tokens
            usage = response.usage if response else None
            upstream_cached_tokens = (
                usage.prompt_tokens_details.cached_tokens
                if usage and usage.prompt_tokens_details
                else 0
            ) or 0
            upstream_cache_read_tokens = (
                usage.cache_read_input_tokens if usage else 0
            ) or 0
            upstream_cache_creation_tokens = (
                usage.cache_creation_input_tokens if usage else 0
            ) or 0

            finish_reason = None
            if response and response.choices and len(response.choices) > 0:
                finish_reason = response.choices[0].finish_reason
            elif not is_success:
                finish_reason = "error"

            # Compute cost on the write path so spend is correct even when no
            # Celery worker runs; `process_uncalculated_costs` stays as a
            # backfill/recalc job for price changes. Provider-native prompt-cache
            # tokens are priced at the provider's discounted multipliers; the
            # gateway cache columns above are semantic-cache accounting only and
            # never feed pricing.
            _, _, cost_known = get_model_price_info(service_name, effective_model)
            if is_success:
                total_cost = calculate_cost(
                    service_name,
                    effective_model,
                    prompt_tokens,
                    completion_tokens,
                    cache_read_tokens=max(
                        upstream_cached_tokens, upstream_cache_read_tokens
                    ),
                    cache_creation_tokens=upstream_cache_creation_tokens,
                )
            else:
                total_cost = 0.0

            extra_metadata: dict[str, Any] = {}
            if byok_credential is not None:
                extra_metadata.update(
                    {
                        "billed": False,
                        "upstream": "tenant",
                        "credential_id": byok_credential.credential_id,
                        "key_suffix": byok_credential.key_suffix,
                    }
                )
            extra_metadata["cost_known"] = bool(cost_known)

            # Attribution: correlation/request id, OpenTelemetry trace id, and
            # bounded caller-supplied tags (customer id, feature, env).
            _cid = correlation_id_ctx_var.get() or None
            _trace_id = (
                format(correlation_trace_id(_cid), "032x")
                if _cid and _cid != "-"
                else None
            )
            log_data = LlmUsageLogCreate(
                service_name=service_name,
                model=effective_model,
                caller_service_name=CALLER_SERVICE_NAME,
                input_text=input_text,
                output_text=output_text,
                prompt_hash=compute_prompt_hash(system_prompt),
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
                upstream_cached_tokens=upstream_cached_tokens,
                upstream_cache_read_input_tokens=upstream_cache_read_tokens,
                upstream_cache_creation_input_tokens=upstream_cache_creation_tokens,
                cost=total_cost,
                cost_calculated=True,
                latency_ms=latency_ms,
                status_code=status_code,
                is_success=is_success,
                error_message=error_message,
                finish_reason=finish_reason,
                extra_metadata=extra_metadata,
                request_id=_cid,
                trace_id=_trace_id,
                metadata=request.metadata,
            )

            await asyncio.to_thread(
                self.llm_usage_service.create_llm_usage_log, log_data
            )
            logger.info(
                f"LLM usage logged successfully for {exact_hash} (success={is_success})"
            )

            # Event bus seam: the cache missed and a provider served this
            # response. This runs inside an already-dispatched background task,
            # so emission never touches client latency, and it covers the
            # blocking and streaming paths in one place. Mock responses are
            # excluded because they are test fixtures, not provider traffic.
            if is_success and response is not None and not is_cache_hit:
                if not is_mock_response(response):
                    cache_info = (
                        response.cache_info
                        if isinstance(response.cache_info, dict)
                        else {}
                    )
                    emit_cache_miss(
                        exact_hash=exact_hash,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        provider=service_name,
                        model=effective_model,
                        intent=cache_info.get("intent"),
                        source=cache_info.get("source") or "provider",
                        cache_mode=config.CACHE_MODE,
                        latency_ms=latency_ms,
                    )

            # Record tokens for TPM limit. BYOK traffic never consumes the
            # operator's capacity, so it is metered but not recorded here.
            if (
                self.llm_quota_service
                and api_key
                and total_tokens > 0
                and is_success
                and byok_credential is None
            ):
                try:
                    await self.llm_quota_service.record_tokens(
                        api_key=api_key,
                        total_tokens=total_tokens,
                        provider=service_name,
                        model=effective_model,
                        user_id=request.user_id,
                    )
                except Exception:
                    logger.exception("Failed to record TPM usage")
        except Exception:
            logger.exception("Failed to log LLM usage")

    async def _log_gateway_request(
        self,
        request: ChatCompletionRequest,
        response: ChatCompletionResponse | None,
        service_name: str,
        start_time: float,
        exact_hash: str,
        model: str | None = None,
        latency_breakdown: dict[str, Any] | None = None,
        error_message: str | None = None,
        routing_decision: RoutingDecision | None = None,
        intent: str | None = None,
        core_operation: str | None = None,
        core_subject: str | None = None,
        subject_modifier: str | None = None,
        action_modifier: str | None = None,
    ) -> int | None:
        """Persist a gateway request trace and return its row id.

        The id is returned so the shadow evaluator can link its row to the trace
        of the request it observed; callers that do not need it may ignore it.
        """
        if getattr(request, "disable_log", False) or not self.gateway_requests_service:
            return None

        try:
            end_time = time.perf_counter()
            latency_ms = int((end_time - start_time) * 1000)
            prompt_text, _, _ = self._prepare_prompts(request)

            if routing_decision is not None:
                final_routing_decision = routing_decision
            elif response:
                source = (
                    response.cache_info.get("source", "llm")
                    if hasattr(response, "cache_info") and response.cache_info
                    else "llm"
                )
                final_routing_decision = RoutingDecision.LLM
                if source == "redis":
                    final_routing_decision = RoutingDecision.REDIS_EXACT
                elif source == "qdrant_exact_path":
                    final_routing_decision = RoutingDecision.QDRANT_EXACT
                elif source == "qdrant_semantic_path":
                    final_routing_decision = RoutingDecision.QDRANT_SEMANTIC
                elif source == "qdrant_fast_path":
                    final_routing_decision = RoutingDecision.QDRANT_FAST
            else:
                final_routing_decision = RoutingDecision.LLM

            cache_info = (
                response.cache_info
                if response and hasattr(response, "cache_info") and response.cache_info
                else {}
            )

            output_text = (
                response.choices[0].message.content
                if response
                and response.choices
                and len(response.choices) > 0
                and response.choices[0].message
                else None
            )
            if (
                output_text is None
                and response
                and response.choices
                and len(response.choices) > 0
                and response.choices[0].message
                and response.choices[0].message.tool_calls
            ):
                output_text = json.dumps(
                    [tc.model_dump() for tc in response.choices[0].message.tool_calls]
                )

            effective_model = model or (
                response.model if response and response.model else request.model
            )

            provider_latency_ms = (
                int(latency_breakdown["provider_ms"])
                if latency_breakdown
                and latency_breakdown.get("provider_ms") is not None
                else None
            )
            if provider_latency_ms is not None and provider_latency_ms > 0:
                record_provider_latency(provider_latency_ms / 1000.0)
            cache_lookup_latency_ms = (
                int(latency_breakdown["cache_lookup_total_ms"])
                if latency_breakdown
                and latency_breakdown.get("cache_lookup_total_ms") is not None
                else None
            )

            eval_status = (
                EvaluationStatus.SKIPPED if error_message else EvaluationStatus.PENDING
            )

            # Semantic hits set `rerank_score`; semantic misses only set the best
            # candidate's `top_1_rerank_score`. Fall back so the trace always
            # records the composite score that drove the accept/reject decision.
            rerank_score = cache_info.get("rerank_score")
            if rerank_score is None:
                rerank_score = cache_info.get("top_1_rerank_score")

            # Attribution: correlation/request id, OpenTelemetry trace id, and
            # bounded caller-supplied tags (customer id, feature, env).
            _cid = correlation_id_ctx_var.get() or None
            _trace_id = (
                format(correlation_trace_id(_cid), "032x")
                if _cid and _cid != "-"
                else None
            )
            log_data = GatewayRequestLogCreate(
                query_text=prompt_text,
                response_text=output_text,
                routing_decision=final_routing_decision,
                provider=service_name,
                model=effective_model,
                point_id=cache_info.get("point_id"),
                exact_hash=exact_hash,
                intent=cache_info.get("intent") or intent,
                core_operation=cache_info.get("core_operation") or core_operation,
                core_subject=cache_info.get("core_subject") or core_subject,
                subject_modifier=cache_info.get("subject_modifier") or subject_modifier,
                action_modifier=cache_info.get("action_modifier") or action_modifier,
                rerank_score=rerank_score,
                score_breakdown=cache_info.get("score_breakdown"),
                latency_ms=latency_ms,
                provider_latency_ms=provider_latency_ms,
                cache_lookup_latency_ms=cache_lookup_latency_ms,
                latency_breakdown=latency_breakdown,
                user_id=request.user_id,
                tenant_id=request.tenant_id,
                session_id=request.session_id,
                conversation_id=request.conversation_id,
                error_message=error_message,
                evaluation_status=eval_status,
                request_id=_cid,
                trace_id=_trace_id,
                metadata=request.metadata,
            )
            row = await asyncio.to_thread(
                self.gateway_requests_service.log_request, log_data
            )
            return getattr(row, "id", None)
        except Exception:
            logger.exception("Failed to log gateway request")
            return None

    @log_latency()
    def _run_stage_zero_guardrails(
        self,
        request: ChatCompletionRequest,
        api_key: str | None = None,
    ) -> tuple[ChatCompletionRequest, GuardrailEvaluationResult]:
        """Evaluate Stage 0 guardrails, logging and aborting on hard-block matches."""
        updated_request, result = self.guardrails_service.evaluate_and_apply(request)
        if result.blocked:
            reason = result.block_reason or "Request blocked by guardrail policy."
            rule_id = ",".join(result.matched_rule_ids) or "policy"
            if not getattr(updated_request, "disable_log", False):
                now = time.perf_counter()
                service_name = (
                    updated_request.service_name or config.DEFAULT_LLM_SERVICE
                )
                exact_hash = self._generate_cache_key(updated_request)
                self._create_background_task(
                    self._log_usage(
                        request=updated_request,
                        response=None,
                        service_name=service_name,
                        start_time=now,
                        exact_hash=exact_hash,
                        api_key=api_key,
                        model=updated_request.model,
                        is_success=False,
                        status_code=403,
                        error_message=reason,
                    )
                )
                self._create_background_task(
                    self._log_gateway_request(
                        request=updated_request,
                        response=None,
                        service_name=service_name,
                        start_time=now,
                        exact_hash=exact_hash,
                        model=updated_request.model,
                        error_message=reason,
                        routing_decision=RoutingDecision.GUARDRAIL_BLOCKED,
                    )
                )
            raise GuardrailBlockedError(
                message=reason,
                rule_id=rule_id,
                severity=result.severity or "medium",
            )
        return updated_request, result

    async def generate_completion(
        self,
        request: ChatCompletionRequest,
        api_key: str | None = None,
        timeout_budget_ms: float | None = None,
        credential: ResolvedProviderCredential | None = None,
    ) -> ChatCompletionResponse:
        """Resolve a completion and stamp its degradation state.

        The cache-degradation scope wraps the whole pipeline so a fail-open cache
        read anywhere below (Redis, Qdrant exact, semantic search) is reported on
        the response instead of only in the logs.
        """
        if self.tenant_policy_service is not None:
            await asyncio.to_thread(
                self.tenant_policy_service.resolve_and_apply_once, request
            )
        request, pii_result = self.pii_scrubber.scrub_request(request)
        request, guardrail_result = self._run_stage_zero_guardrails(
            request, api_key=api_key
        )
        request, opt_result = await self.prompt_optimizer.optimize_async(request)
        service_name = request.service_name or config.DEFAULT_LLM_SERVICE
        if credential is None:
            credential = await self._resolve_byok_credential(request, service_name)
        request._byok_credential = credential
        span_attrs = {
            GEN_AI_SYSTEM: service_name,
            GEN_AI_REQUEST_MODEL: request.model,
            GEN_AI_REQUEST_TEMPERATURE: request.temperature,
            GEN_AI_REQUEST_TOP_P: request.top_p,
            GEN_AI_REQUEST_MAX_TOKENS: request.max_tokens,
            ECHOGATE_TENANT_ID: request.tenant_id,
            ECHOGATE_USER_ID: request.user_id,
            ECHOGATE_SESSION_ID: request.session_id,
            ECHOGATE_CONVERSATION_ID: request.conversation_id,
        }
        with trace_span(SPAN_GENERATE_COMPLETION, span_attrs) as span:
            with cache_degradation_scope():
                response = await self._generate_completion_impl(
                    request, api_key, timeout_budget_ms, credential=credential
                )
                if pii_result.applied:
                    response._pii_scrubbing_result = pii_result
                if guardrail_result.applied:
                    response._guardrail_result = guardrail_result
                if opt_result.applied:
                    response._prompt_optimization_result = opt_result
                served_from_cache = is_cache_hit(response.cache_info)
                degradation = resolve_degradation_state(
                    getattr(response, "_degradation_state", None),
                    served_from_cache=served_from_cache,
                )
                response._degradation_state = degradation
                if span.is_recording():
                    span.set_attribute(ECHOGATE_CACHE_HIT, served_from_cache)
                    span.set_attribute(ECHOGATE_DEGRADATION_STATE, degradation)
                    if response.usage:
                        span.set_attribute(
                            GEN_AI_USAGE_PROMPT_TOKENS, response.usage.prompt_tokens
                        )
                        span.set_attribute(
                            GEN_AI_USAGE_COMPLETION_TOKENS,
                            response.usage.completion_tokens,
                        )
                        span.set_attribute(
                            GEN_AI_USAGE_TOTAL_TOKENS, response.usage.total_tokens
                        )
                return response

    async def _generate_completion_impl(
        self,
        request: ChatCompletionRequest,
        api_key: str | None = None,
        timeout_budget_ms: float | None = None,
        credential: ResolvedProviderCredential | None = None,
    ) -> ChatCompletionResponse:
        start_time = time.perf_counter()
        breakdown: dict[str, Any] = {}
        service_name = request.service_name or config.DEFAULT_LLM_SERVICE
        logger.info(f"Generating completion for service {service_name}")

        prompt_text, _, _ = self._prepare_prompts(request)
        exact_hash = self._generate_cache_key(request)

        actual_service = service_name
        actual_model = request.model
        provider_error: str | None = None
        provider_exception: BaseException | None = None
        response: ChatCompletionResponse | None = None
        intent: IntentEnum | None = None
        time_sensitivity = 0.0
        core_operation: str | None = None
        core_subject: str | None = None
        subject_modifier: str | None = None
        action_modifier: str | None = None
        miss_cache_info = None
        embeddings = None
        shadow_mode = config.CACHE_MODE == "shadow"

        try:
            if request.cache_bypassed:
                logger.info(
                    "cache bypassed: skipping serving-time cache lookups for %s",
                    exact_hash,
                )
            elif shadow_mode:
                # Observation-only: no cache read may touch the serving path, and
                # the response is served exclusively by a provider. The cache
                # pipeline (lookup + write) runs after the response is returned.
                logger.info(
                    "CACHE_MODE=shadow: bypassing serving-time cache lookups for %s",
                    exact_hash,
                )
            else:
                response, semantic_result = await self._lookup_serving_cache(
                    exact_hash=exact_hash,
                    service_name=service_name,
                    request=request,
                    prompt_text=prompt_text,
                    breakdown=breakdown,
                )
                if response:
                    self._record_cache_hit(response)
                    return response

                # Extract intent and other metadata if intent classification has been called already
                assert semantic_result is not None
                intent = semantic_result.get("intent", None)
                time_sensitivity = semantic_result.get("time_sensitivity", 0.0)
                core_operation = semantic_result.get("core_operation", None)
                core_subject = semantic_result.get("core_subject", None)
                subject_modifier = semantic_result.get("subject_modifier", None)
                action_modifier = semantic_result.get("action_modifier", None)
                miss_cache_info = semantic_result.get("miss_cache_info")
                self._strip_leaky_cache_info_fields(miss_cache_info)
                embeddings = semantic_result.get("embeddings")

            t_provider_start = time.perf_counter()
            max_retries = (
                request.retries
                if request.retries is not None
                else config.LLM_MAX_RETRIES
            )
            try:
                (
                    response,
                    actual_service,
                    actual_model,
                ) = await self._call_provider_with_retry(
                    request=request,
                    service_name=service_name,
                    max_retries=max_retries,
                    timeout_seconds=config.LLM_PROVIDER_TIMEOUT_SECONDS,
                    fallback_service=config.FALLBACK_LLM_SERVICE,
                    fallback_model=config.FALLBACK_LLM_MODEL,
                    api_key=api_key,
                    exact_hash=exact_hash,
                    timeout_budget_ms=timeout_budget_ms,
                    provider_api_key=credential.secret if credential else None,
                    credential=credential,
                )
            except Exception as e:
                provider_error = str(e)
                provider_exception = e
                if (
                    config.USE_FALLBACK_LLM == "true"
                    and config.FALLBACK_LLM_SERVICE
                    and (
                        getattr(request, "allowed_providers", None) is None
                        or config.FALLBACK_LLM_SERVICE.strip().lower()
                        in request.allowed_providers
                    )
                    and not (
                        isinstance(e, HTTPException)
                        and e.status_code in (400, 401, 403, 500)
                    )
                ):
                    actual_service = config.FALLBACK_LLM_SERVICE
                    if config.FALLBACK_LLM_MODEL:
                        actual_model = config.FALLBACK_LLM_MODEL
                raise
            finally:
                t_provider_end = time.perf_counter()
                breakdown["provider_ms"] = round(
                    (t_provider_end - t_provider_start) * 1000, 2
                )

            if response and response.choices and not is_mock_response(response):
                cache_info = {
                    "matched": False,
                    "score": 0.0,
                    "source": "llm",
                    "cache_hit": False,
                    "point_id": None,
                    "intent": intent.value if intent else IntentEnum.EMPTY.value,
                    "query": prompt_text,
                    "accepted": False,
                    "core_operation": core_operation,
                    "core_subject": core_subject,
                    "subject_modifier": subject_modifier,
                    "action_modifier": action_modifier,
                    # Read by the cache write path for value-aware retention; the
                    # final breakdown is attached once the request finishes.
                    "latency_breakdown": {"provider_ms": breakdown.get("provider_ms")},
                }
                if miss_cache_info:
                    cache_info.update(miss_cache_info)

                response.cache_info = cache_info
                breakdown["cache_write_ms"] = 0.0

                if request.cache_bypassed or request.cache_ttl == 0:
                    logger.info(
                        "cache bypassed or cache_ttl=0: skipping cache write for %s",
                        exact_hash,
                    )
                elif shadow_mode:
                    # The shadow evaluator performs the cache write itself, after
                    # it has recorded what the lookup would have returned.
                    logger.info(
                        "CACHE_MODE=shadow: deferring cache write for %s to the "
                        "shadow evaluator",
                        exact_hash,
                    )
                else:
                    # Offload cache persistence to background task so client latency is unaffected
                    self._create_background_task(
                        self._background_save_cache(
                            request=request,
                            response=response.model_copy(deep=True),
                            exact_hash=exact_hash,
                            service_name=actual_service,
                            model=actual_model,
                            intent=intent,
                            time_sensitivity=time_sensitivity,
                            core_operation=core_operation,
                            core_subject=core_subject,
                            subject_modifier=subject_modifier,
                            action_modifier=action_modifier,
                            embeddings=embeddings,
                        )
                    )
            elif response and is_mock_response(response):
                logger.warning(
                    f"Mock response generated for {exact_hash}. Skipping cache writes."
                )
                cache_info = {
                    "matched": False,
                    "score": 0.0,
                    "source": "mock",
                    "cache_hit": False,
                    "point_id": None,
                    "intent": intent.value if intent else IntentEnum.EMPTY.value,
                    "query": prompt_text,
                    "accepted": False,
                }
                if miss_cache_info:
                    cache_info.update(miss_cache_info)
                response.cache_info = cache_info

            return response
        except Exception as e:
            if not provider_error:
                provider_error = str(e)
                provider_exception = e
            raise
        finally:
            end_time = time.perf_counter()
            total_duration = round((end_time - start_time) * 1000, 2)
            breakdown["total_ms"] = total_duration

            cache_lookup_total = (
                breakdown.get("redis_exact_ms", 0.0)
                + breakdown.get("qdrant_exact_ms", 0.0)
                + breakdown.get("cache_lookup_total_ms", 0.0)
            )
            breakdown["cache_lookup_total_ms"] = round(cache_lookup_total, 2)

            if response:
                if not hasattr(response, "cache_info") or response.cache_info is None:
                    response.cache_info = {}
                response.cache_info["exact_hash"] = exact_hash
                response.cache_info["latency_breakdown"] = breakdown

                self._create_background_task(
                    self._log_usage(
                        request=request,
                        response=response,
                        service_name=actual_service,
                        start_time=start_time,
                        exact_hash=exact_hash,
                        api_key=api_key,
                        model=actual_model,
                    )
                )
                gateway_log_task = (
                    None
                    if getattr(request, "disable_log", False)
                    else self._create_background_task(
                        self._log_gateway_request(
                            request=request,
                            response=response,
                            service_name=actual_service,
                            start_time=start_time,
                            exact_hash=exact_hash,
                            model=actual_model,
                            latency_breakdown=breakdown,
                        )
                    )
                )
                if shadow_mode and self._should_run_shadow_evaluation(
                    response, request=request
                ):
                    self._create_background_task(
                        self._background_shadow_evaluate(
                            request=request,
                            response=response.model_copy(deep=True),
                            exact_hash=exact_hash,
                            service_name=actual_service,
                            model=actual_model,
                            gateway_log_task=gateway_log_task,
                        )
                    )
                elif not shadow_mode and self._should_run_cache_audit(
                    response, request=request
                ):
                    self._create_background_task(
                        self._background_cache_audit(
                            request=request,
                            cached_response=response.model_copy(deep=True),
                            exact_hash=exact_hash,
                            service_name=actual_service,
                            model=actual_model,
                            gateway_log_task=gateway_log_task,
                            api_key=api_key,
                        )
                    )
            elif provider_exception is not None:
                status_code = (
                    provider_exception.status_code
                    if isinstance(provider_exception, HTTPException)
                    else 500
                )
                error_detail = (
                    str(provider_exception.detail)
                    if isinstance(provider_exception, HTTPException)
                    else (provider_error or str(provider_exception))
                )
                self._create_background_task(
                    self._log_usage(
                        request=request,
                        response=None,
                        service_name=actual_service,
                        start_time=start_time,
                        exact_hash=exact_hash,
                        api_key=api_key,
                        model=actual_model,
                        is_success=False,
                        status_code=status_code,
                        error_message=error_detail,
                    )
                )
                if not getattr(request, "disable_log", False):
                    self._create_background_task(
                        self._log_gateway_request(
                            request=request,
                            response=None,
                            service_name=actual_service,
                            start_time=start_time,
                            exact_hash=exact_hash,
                            model=actual_model,
                            latency_breakdown=breakdown,
                            error_message=error_detail,
                            routing_decision=RoutingDecision.LLM,
                            intent=intent.value
                            if (intent and hasattr(intent, "value"))
                            else None,
                            core_operation=core_operation,
                            core_subject=core_subject,
                            subject_modifier=subject_modifier,
                            action_modifier=action_modifier,
                        )
                    )

    async def get_instant_cache_hit(
        self,
        request: ChatCompletionRequest,
        api_key: str | None = None,
    ) -> ChatCompletionResponse | None:
        """Serve an opt-in cache hit as a whole response instead of SSE chunks.

        Used when a `stream: true` request carries `X-Cache-Prefer: instant`: the
        caller wants JSON rather than a replayed stream. A miss returns ``None``
        and the caller streams from the provider with ``skip_cache_lookup=True``,
        so these lookups are not paid for twice. Lookup order, Redis backfill,
        hit counting, auditing, and usage/trace logging mirror the serving path,
        because this *is* the serving path for these requests.
        """
        if self.tenant_policy_service is not None:
            await asyncio.to_thread(
                self.tenant_policy_service.resolve_and_apply_once, request
            )
        request, pii_result = self.pii_scrubber.scrub_request(request)
        request, guardrail_result = self._run_stage_zero_guardrails(
            request, api_key=api_key
        )
        request, opt_result = await self.prompt_optimizer.optimize_async(request)
        if config.CACHE_MODE == "shadow" or request.cache_bypassed:
            # Shadow mode or a bypassed cache never reads the cache, so there is nothing to serve.
            return None

        start_time = time.perf_counter()
        breakdown: dict[str, Any] = {}
        exact_hash = self._generate_cache_key(request)
        prompt_text, _, _ = self._prepare_prompts(request)
        service_name = request.service_name or config.DEFAULT_LLM_SERVICE
        model = request.model

        _sem_start = time.perf_counter()
        response, _semantic = await self._lookup_serving_cache(
            exact_hash=exact_hash,
            service_name=service_name,
            request=request,
            prompt_text=prompt_text,
            breakdown=breakdown,
        )
        # Preserve the instant path's cache_lookup_total_ms accounting.
        breakdown["cache_lookup_total_ms"] = round(
            (time.perf_counter() - _sem_start) * 1000, 2
        )

        if response is None:
            logger.info(
                "X-Cache-Prefer=instant miss for %s; streaming from the provider",
                exact_hash,
            )
            return None

        breakdown["total_ms"] = round((time.perf_counter() - start_time) * 1000, 2)
        response.cache_info = response.cache_info or {}
        response.cache_info["exact_hash"] = exact_hash
        response.cache_info["latency_breakdown"] = breakdown

        self._record_cache_hit(response)
        self._create_background_task(
            self._log_usage(
                request=request,
                response=response,
                service_name=service_name,
                start_time=start_time,
                exact_hash=exact_hash,
                api_key=api_key,
                model=model,
            )
        )
        gateway_log_task = self._create_background_task(
            self._log_gateway_request(
                request=request,
                response=response,
                service_name=service_name,
                start_time=start_time,
                exact_hash=exact_hash,
                model=model,
                latency_breakdown=breakdown,
            )
        )
        if self._should_run_cache_audit(response):
            self._create_background_task(
                self._background_cache_audit(
                    request=request,
                    cached_response=response.model_copy(deep=True),
                    exact_hash=exact_hash,
                    service_name=service_name,
                    model=model,
                    gateway_log_task=gateway_log_task,
                    api_key=api_key,
                )
            )
        if pii_result.applied:
            response._pii_scrubbing_result = pii_result
        if guardrail_result.applied:
            response._guardrail_result = guardrail_result
        if opt_result.applied:
            response._prompt_optimization_result = opt_result
        return response

    async def generate_stream(
        self,
        request: ChatCompletionRequest,
        api_key: str | None = None,
        timeout_budget_ms: float | None = None,
        skip_cache_lookup: bool = False,
        credential: ResolvedProviderCredential | None = None,
    ) -> AsyncIterator[ChatCompletionChunk]:
        """Stream a completion, tagging the first chunk with its degradation state.

        The controller reads that tag before the response headers are sent, so a
        streamed answer served by a fallback provider or after a failed cache read
        no longer reports ``none``.

        ``skip_cache_lookup`` is set by the controller after an
        `X-Cache-Prefer: instant` miss already ran the lookup pipeline, so the
        stream does not pay for it a second time.
        """
        if self.tenant_policy_service is not None:
            await asyncio.to_thread(
                self.tenant_policy_service.resolve_and_apply_once, request
            )
        request, pii_result = self.pii_scrubber.scrub_request(request)
        request, guardrail_result = self._run_stage_zero_guardrails(
            request, api_key=api_key
        )
        request, opt_result = await self.prompt_optimizer.optimize_async(request)
        service_name = request.service_name or config.DEFAULT_LLM_SERVICE
        if credential is None:
            credential = await self._resolve_byok_credential(request, service_name)
        request._byok_credential = credential
        span_attrs = {
            GEN_AI_SYSTEM: service_name,
            GEN_AI_REQUEST_MODEL: request.model,
            ECHOGATE_TENANT_ID: request.tenant_id,
            ECHOGATE_USER_ID: request.user_id,
            ECHOGATE_SESSION_ID: request.session_id,
            ECHOGATE_CONVERSATION_ID: request.conversation_id,
        }
        with trace_span(SPAN_GENERATE_STREAM, span_attrs):
            with cache_degradation_scope():
                first = True
                async for chunk in self._generate_stream_impl(
                    request,
                    api_key,
                    timeout_budget_ms,
                    skip_cache_lookup,
                    credential=credential,
                ):
                    if first:
                        first = False
                        if pii_result.applied:
                            chunk._pii_scrubbing_result = pii_result
                        if guardrail_result.applied:
                            chunk._guardrail_result = guardrail_result
                        if opt_result.applied:
                            chunk._prompt_optimization_result = opt_result
                        provider_state = getattr(chunk, "_degradation_state", None)
                        chunk._degradation_state = resolve_degradation_state(
                            provider_state,
                            # Untagged first chunks come from the cache paths.
                            served_from_cache=provider_state is None,
                        )
                    yield chunk

    async def _generate_stream_impl(
        self,
        request: ChatCompletionRequest,
        api_key: str | None = None,
        timeout_budget_ms: float | None = None,
        skip_cache_lookup: bool = False,
        credential: ResolvedProviderCredential | None = None,
    ) -> AsyncIterator[ChatCompletionChunk]:
        start_time = time.perf_counter()
        breakdown: dict[str, Any] = {}
        service_name = request.service_name or config.DEFAULT_LLM_SERVICE
        logger.info(f"Generating streaming completion for service {service_name}")

        prompt_text, _, _ = self._prepare_prompts(request)
        exact_hash = self._generate_cache_key(request)

        actual_service = service_name
        actual_model = request.model
        provider_error: str | None = None
        provider_exception: BaseException | None = None
        response: ChatCompletionResponse | None = None
        intent: IntentEnum | None = None
        time_sensitivity = 0.0
        core_operation: str | None = None
        core_subject: str | None = None
        subject_modifier: str | None = None
        action_modifier: str | None = None
        miss_cache_info = None
        embeddings = None
        shadow_mode = config.CACHE_MODE == "shadow"

        try:
            if request.cache_bypassed or skip_cache_lookup:
                logger.info(
                    "Bypassing cache lookups for %s (cache_bypassed=%s, skip_cache_lookup=%s); "
                    "streaming from the provider",
                    exact_hash,
                    request.cache_bypassed,
                    skip_cache_lookup,
                )
            elif shadow_mode:
                logger.info(
                    "CACHE_MODE=shadow: bypassing serving-time cache lookups for %s",
                    exact_hash,
                )
            else:
                response, semantic_result = await self._lookup_serving_cache(
                    exact_hash=exact_hash,
                    service_name=service_name,
                    request=request,
                    prompt_text=prompt_text,
                    breakdown=breakdown,
                )
                if response:
                    self._record_cache_hit(response)
                    words_per_chunk = getattr(config, "STREAM_CACHE_WORDS_PER_CHUNK", 3)
                    chunks = response_to_stream_chunks_natural(
                        response, words_per_chunk=words_per_chunk
                    )
                    pacing_enabled = (
                        request.stream_pacing
                        if request.stream_pacing is not None
                        else getattr(config, "STREAM_CACHE_PACING_ENABLED", True)
                    )
                    pacing_delay_ms = (
                        request.stream_pacing_delay_ms
                        if request.stream_pacing_delay_ms is not None
                        else getattr(config, "STREAM_CACHE_PACING_DELAY_MS", 8.0)
                    )
                    pacing_delay_sec = (
                        (pacing_delay_ms / 1000.0)
                        if pacing_enabled and pacing_delay_ms > 0
                        else 0.0
                    )
                    for chunk in chunks:
                        yield chunk
                        if (
                            pacing_delay_sec > 0
                            and chunk.choices
                            and (
                                chunk.choices[0].delta.content
                                or chunk.choices[0].delta.reasoning_content
                            )
                        ):
                            await asyncio.sleep(pacing_delay_sec)
                    return

                # Extract intent and other metadata if intent classification has been called already
                assert semantic_result is not None
                intent = semantic_result.get("intent", None)
                time_sensitivity = semantic_result.get("time_sensitivity", 0.0)
                core_operation = semantic_result.get("core_operation", None)
                core_subject = semantic_result.get("core_subject", None)
                subject_modifier = semantic_result.get("subject_modifier", None)
                action_modifier = semantic_result.get("action_modifier", None)
                miss_cache_info = semantic_result.get("miss_cache_info")
                self._strip_leaky_cache_info_fields(miss_cache_info)
                embeddings = semantic_result.get("embeddings")

            # 4. Stream from provider with guarded accumulator
            accumulator = StreamAccumulator(
                model=request.model,
                request_id=f"chatcmpl-{uuid.uuid4().hex}",
                max_content_bytes=config.STREAM_MAX_CONTENT_BYTES,
            )

            t_provider_start = time.perf_counter()
            try:
                stream = self._stream_from_provider_with_fallback(
                    request=request,
                    service_name=service_name,
                    fallback_service=config.FALLBACK_LLM_SERVICE,
                    fallback_model=config.FALLBACK_LLM_MODEL,
                    api_key=api_key,
                    exact_hash=exact_hash,
                    timeout_budget_ms=timeout_budget_ms,
                    provider_api_key=credential.secret if credential else None,
                    credential=credential,
                )
                async for chunk, chunk_svc, chunk_model in stream:
                    actual_service = chunk_svc
                    actual_model = chunk_model
                    accumulator.add_chunk(chunk)
                    yield chunk
            except Exception as e:
                provider_error = str(e)
                provider_exception = e
                if (
                    config.USE_FALLBACK_LLM == "true"
                    and config.FALLBACK_LLM_SERVICE
                    and (
                        getattr(request, "allowed_providers", None) is None
                        or config.FALLBACK_LLM_SERVICE.strip().lower()
                        in request.allowed_providers
                    )
                    and not (
                        isinstance(e, HTTPException)
                        and e.status_code in (400, 401, 403, 500)
                    )
                ):
                    actual_service = config.FALLBACK_LLM_SERVICE
                    if config.FALLBACK_LLM_MODEL:
                        actual_model = config.FALLBACK_LLM_MODEL
                raise
            finally:
                t_provider_end = time.perf_counter()
                breakdown["provider_ms"] = round(
                    (t_provider_end - t_provider_start) * 1000, 2
                )

            # Build full response from accumulator
            response = accumulator.build_response()
            if actual_model:
                response.model = actual_model

            if response and response.choices and not is_mock_response(response):
                cache_info = {
                    "matched": False,
                    "score": 0.0,
                    "source": "llm",
                    "cache_hit": False,
                    "point_id": None,
                    "intent": intent.value if intent else IntentEnum.EMPTY.value,
                    "query": prompt_text,
                    "accepted": False,
                    "core_operation": core_operation,
                    "core_subject": core_subject,
                    "subject_modifier": subject_modifier,
                    "action_modifier": action_modifier,
                    # Read by the cache write path for value-aware retention; the
                    # final breakdown is attached once the request finishes.
                    "latency_breakdown": {"provider_ms": breakdown.get("provider_ms")},
                }
                if miss_cache_info:
                    cache_info.update(miss_cache_info)

                if accumulator.overflowed:
                    logger.warning(
                        f"Stream content exceeded memory guardrail ({accumulator.max_content_bytes} bytes). Skipping cache persistence."
                    )
                    cache_info["overflowed"] = True
                    response.cache_info = cache_info
                else:
                    response.cache_info = cache_info
                    breakdown["cache_write_ms"] = 0.0

                    if request.cache_bypassed or request.cache_ttl == 0:
                        logger.info(
                            "cache bypassed or cache_ttl=0: skipping cache write for stream %s",
                            exact_hash,
                        )
                    elif shadow_mode:
                        # The shadow evaluator performs the cache write itself,
                        # after recording what the lookup would have returned.
                        logger.info(
                            "CACHE_MODE=shadow: deferring cache write for %s to "
                            "the shadow evaluator",
                            exact_hash,
                        )
                    else:
                        # Offload cache persistence to background task so client latency is unaffected
                        self._create_background_task(
                            self._background_save_cache(
                                request=request,
                                response=response.model_copy(deep=True),
                                exact_hash=exact_hash,
                                service_name=actual_service,
                                model=actual_model,
                                intent=intent,
                                time_sensitivity=time_sensitivity,
                                core_operation=core_operation,
                                core_subject=core_subject,
                                subject_modifier=subject_modifier,
                                action_modifier=action_modifier,
                                embeddings=embeddings,
                            )
                        )
            elif response and is_mock_response(response):
                logger.warning(
                    f"Mock response generated for {exact_hash}. Skipping cache writes."
                )
                cache_info = {
                    "matched": False,
                    "score": 0.0,
                    "source": "mock",
                    "cache_hit": False,
                    "point_id": None,
                    "intent": intent.value if intent else IntentEnum.EMPTY.value,
                    "query": prompt_text,
                    "accepted": False,
                }
                if miss_cache_info:
                    cache_info.update(miss_cache_info)
                response.cache_info = cache_info

            return
        except Exception as e:
            if not provider_error:
                provider_error = str(e)
                provider_exception = e
            raise
        finally:
            end_time = time.perf_counter()
            total_duration = round((end_time - start_time) * 1000, 2)
            breakdown["total_ms"] = total_duration

            cache_lookup_total = (
                breakdown.get("redis_exact_ms", 0.0)
                + breakdown.get("qdrant_exact_ms", 0.0)
                + breakdown.get("cache_lookup_total_ms", 0.0)
            )
            breakdown["cache_lookup_total_ms"] = round(cache_lookup_total, 2)

            if response:
                if not hasattr(response, "cache_info") or response.cache_info is None:
                    response.cache_info = {}
                response.cache_info["exact_hash"] = exact_hash
                response.cache_info["latency_breakdown"] = breakdown

                self._create_background_task(
                    self._log_usage(
                        request=request,
                        response=response,
                        service_name=actual_service,
                        start_time=start_time,
                        exact_hash=exact_hash,
                        api_key=api_key,
                        model=actual_model,
                    )
                )
                gateway_log_task = (
                    None
                    if getattr(request, "disable_log", False)
                    else self._create_background_task(
                        self._log_gateway_request(
                            request=request,
                            response=response,
                            service_name=actual_service,
                            start_time=start_time,
                            exact_hash=exact_hash,
                            model=actual_model,
                            latency_breakdown=breakdown,
                        )
                    )
                )
                if shadow_mode and self._should_run_shadow_evaluation(
                    response, request=request
                ):
                    self._create_background_task(
                        self._background_shadow_evaluate(
                            request=request,
                            response=response.model_copy(deep=True),
                            exact_hash=exact_hash,
                            service_name=actual_service,
                            model=actual_model,
                            gateway_log_task=gateway_log_task,
                        )
                    )
                elif not shadow_mode and self._should_run_cache_audit(
                    response, request=request
                ):
                    self._create_background_task(
                        self._background_cache_audit(
                            request=request,
                            cached_response=response.model_copy(deep=True),
                            exact_hash=exact_hash,
                            service_name=actual_service,
                            model=actual_model,
                            gateway_log_task=gateway_log_task,
                            api_key=api_key,
                        )
                    )
            elif provider_exception is not None:
                status_code = (
                    provider_exception.status_code
                    if isinstance(provider_exception, HTTPException)
                    else 500
                )
                error_detail = (
                    str(provider_exception.detail)
                    if isinstance(provider_exception, HTTPException)
                    else (provider_error or str(provider_exception))
                )
                self._create_background_task(
                    self._log_usage(
                        request=request,
                        response=None,
                        service_name=actual_service,
                        start_time=start_time,
                        exact_hash=exact_hash,
                        api_key=api_key,
                        model=actual_model,
                        is_success=False,
                        status_code=status_code,
                        error_message=error_detail,
                    )
                )
                if not getattr(request, "disable_log", False):
                    self._create_background_task(
                        self._log_gateway_request(
                            request=request,
                            response=None,
                            service_name=actual_service,
                            start_time=start_time,
                            exact_hash=exact_hash,
                            model=actual_model,
                            latency_breakdown=breakdown,
                            error_message=error_detail,
                            routing_decision=RoutingDecision.LLM,
                            intent=intent.value
                            if (intent and hasattr(intent, "value"))
                            else None,
                            core_operation=core_operation,
                            core_subject=core_subject,
                            subject_modifier=subject_modifier,
                            action_modifier=action_modifier,
                        )
                    )

"""Gateway orchestration for the public embeddings and rerank surfaces.

Both endpoints are primary capabilities, not cache lookups: an inference outage
is a structured ``503`` with ``error_code: inference_unavailable`` and
``Retry-After`` rather than a fail-open fallback. Successful calls consume the
caller's quota, write a usage row, and persist a gateway trace.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import math
import struct
import time
import uuid
from typing import Any

from fastapi import HTTPException, Request, status

from app.core.config import config
from app.core.constants import (
    CALLER_SERVICE_NAME,
    EchoGateHeaders,
    ErrorCode,
)
from app.core.logger import correlation_id_ctx_var
from app.core.telemetry import correlation_trace_id
from app.modules.data_plane.data_plane_schema import (
    EmbeddingData,
    EmbeddingsRequest,
    EmbeddingsResponse,
    EmbeddingUsage,
    RerankRequest,
    RerankResponse,
    RerankResult,
    RerankUsage,
)
from app.modules.gateway_requests.gateway_requests_schema import (
    EvaluationStatus,
    GatewayRequestLogCreate,
    RoutingDecision,
)
from app.modules.inference.inference_client import (
    InferenceClient,
    InferenceError,
    InferenceRequestError,
    InferenceUnavailable,
)
from app.modules.llm_quota.llm_quota_service import LlmQuotaService
from app.modules.llm_usage.llm_usage_schema import LlmUsageLogCreate
from app.modules.llm_usage.llm_usage_service import LlmUsageService

logger = logging.getLogger(__name__)

INFERENCE_PROVIDER = "inference"

# OpenAI-style and Cohere/Jina-style model names clients pass out of the box.
# They select the gateway's configured role instead of being rejected by the
# engine as an unknown model id.
_EMBEDDING_ALIASES = frozenset(
    {
        "text-embedding-3-small",
        "text-embedding-3-large",
        "text-embedding-ada-002",
        "text-embedding-embedding",
        "embed",
    }
)
_RERANK_ALIASES = frozenset(
    {
        "rerank",
        "rerank-v1",
        "rerank-v2",
        "rerank-v3",
        "rerank-v3.5",
        "rerank-english-v2.0",
        "rerank-english-v3.0",
        "rerank-multilingual-v2.0",
        "rerank-multilingual-v3.0",
        "rerank-english-v3.5",
        "rerank-multilingual-v3.5",
        "cohere-rerank",
        "jina-reranker-v2",
        "jina-reranker-v2-base-multilingual",
        "jina-reranker-v1-base-en",
    }
)


def _basename(model: str) -> str:
    return model.strip().rsplit("/", 1)[-1].lower()


def _is_known_model(requested: str, configured: tuple[str, ...]) -> bool:
    norm = requested.strip().lower()
    if not norm:
        return False
    for candidate in configured:
        if not candidate:
            continue
        if norm == candidate.strip().lower() or (
            _basename(norm) == _basename(candidate) and "/" in norm
        ):
            return True
    return False


def _resolve_model(
    requested: str | None,
    *,
    configured: tuple[str, ...],
    pin: str,
    aliases: frozenset[str],
) -> str | None:
    """Map a public model name to the engine pin, or keep an unknown custom id.

    Known gateway/OpenAI/Cohere names use the configured role (``pin`` when set,
    otherwise role routing); an arbitrary custom id is forwarded so engines that
    host multiple models can serve it and unknown ids still fail at the engine.
    """
    if not requested or not requested.strip():
        return pin or None
    norm = requested.strip()
    if norm.lower() in aliases or _is_known_model(norm, configured):
        return pin or None
    return norm


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exp = math.exp(value)
    return exp / (1.0 + exp)


def _estimate_tokens(texts: list[str]) -> int:
    return sum(len(text.split()) for text in texts)


def _encode_vector(vector: list[float], encoding_format: str) -> list[float] | str:
    if encoding_format != "base64":
        return vector
    if not vector:
        return ""
    packed = struct.pack(f"<{len(vector)}f", *(float(v) for v in vector))
    return base64.b64encode(packed).decode("ascii")


def _identity(http_request: Request) -> dict[str, Any]:
    state = getattr(http_request, "state", None)
    api_key = getattr(state, "api_key", None)
    user_id = getattr(state, "user_id", None)
    # Keep this identical to LlmQuotaGuard's key derivation so record_tokens
    # updates the TPM bucket check_quota just incremented.
    user = user_id or getattr(state, "user", None)
    bucket_id = getattr(state, "bucket_id", None) or api_key
    return {
        "api_key": api_key,
        "user_id": user_id,
        "quota_user": user,
        "bucket_id": bucket_id,
        "tenant_id": getattr(state, "tenant_id", None),
    }


def _correlation() -> tuple[str | None, str | None]:
    cid = correlation_id_ctx_var.get() or None
    if cid == "-":
        cid = None
    trace_id = format(correlation_trace_id(cid), "032x") if cid else None
    return cid, trace_id


def _session_ids(http_request: Request) -> tuple[str | None, str | None]:
    headers = http_request.headers
    session_id = headers.get(EchoGateHeaders.SESSION_ID) or headers.get(
        "X-EchoGate-Session-ID"
    )
    conversation_id = headers.get(EchoGateHeaders.CONVERSATION_ID) or headers.get(
        "X-EchoGate-Conversation-ID"
    )
    return session_id, conversation_id


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _call_inference(fn, *args, **kwargs) -> Any:
    """Run a sync stub or async client method without blocking the event loop."""
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _error_detail(exc: BaseException, capability: str) -> HTTPException:
    if isinstance(exc, InferenceRequestError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": f"Inference engine rejected the {capability} request: {exc}",
                "error_code": ErrorCode.INFERENCE_INVALID_REQUEST,
                "provider": INFERENCE_PROVIDER,
            },
        )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "message": f"Inference engine unavailable for {capability}: {exc}",
            "error_code": ErrorCode.INFERENCE_UNAVAILABLE,
            "provider": INFERENCE_PROVIDER,
        },
        headers={
            "Retry-After": str(
                max(1, int(getattr(config, "RETRY_AFTER_DEFAULT_SECONDS", 5)))
            )
        },
    )


async def _record(
    *,
    http_request: Request,
    request_model: str | None,
    served_model: str,
    capability: str,
    routing_decision: RoutingDecision,
    query_text: str,
    response_text: str | None,
    input_text: str | None,
    output_text: str | None,
    prompt_tokens: int,
    total_tokens: int,
    extra_metadata: dict[str, Any],
    latency_ms: int,
    status_code: int,
    is_success: bool,
    error_message: str | None,
    metadata: dict[str, Any] | None,
    quota_service: LlmQuotaService | None,
    trace_service,
    usage_service: LlmUsageService | None,
) -> None:
    """Best-effort quota, usage, and trace persistence.

    Accounting failures are logged and swallowed: they must never turn a
    successful inference call into a client-visible error.
    """
    ident = _identity(http_request)
    cid, trace_id = _correlation()
    session_id, conversation_id = _session_ids(http_request)

    if (
        is_success
        and quota_service is not None
        and ident["bucket_id"]
        and total_tokens > 0
    ):
        try:
            await _maybe_await(
                quota_service.record_tokens(
                    api_key=str(ident["bucket_id"]),
                    total_tokens=total_tokens,
                    provider=INFERENCE_PROVIDER,
                    model=request_model,
                    user_id=ident["quota_user"],
                )
            )
        except Exception:
            logger.exception("Failed to record %s TPM usage", capability)

    if usage_service is not None:
        try:
            log_data = LlmUsageLogCreate(
                service_name=INFERENCE_PROVIDER,
                model=served_model or request_model or capability,
                caller_service_name=CALLER_SERVICE_NAME,
                input_text=input_text,
                output_text=output_text,
                user_id=ident["user_id"],
                tenant_id=ident["tenant_id"],
                prompt_tokens=prompt_tokens,
                completion_tokens=0,
                total_tokens=total_tokens,
                cache_read_tokens=0,
                cache_creation_tokens=0,
                cost=0.0,
                cost_calculated=True,
                latency_ms=latency_ms,
                status_code=status_code,
                is_success=is_success,
                error_message=error_message,
                extra_metadata={"capability": capability, **extra_metadata},
                request_id=cid,
                trace_id=trace_id,
                metadata=metadata,
            )
            await _maybe_await(
                await asyncio.to_thread(usage_service.create_llm_usage_log, log_data)
            )
        except Exception:
            logger.exception("Failed to log %s usage", capability)

    if trace_service is None:
        return
    try:
        trace_data = GatewayRequestLogCreate(
            query_text=query_text,
            response_text=response_text,
            routing_decision=routing_decision,
            provider=INFERENCE_PROVIDER,
            model=served_model or request_model,
            latency_ms=latency_ms,
            provider_latency_ms=latency_ms,
            user_id=ident["user_id"],
            tenant_id=ident["tenant_id"],
            session_id=session_id,
            conversation_id=conversation_id,
            error_message=error_message,
            evaluation_status=EvaluationStatus.SKIPPED,
            request_id=cid,
            trace_id=trace_id,
            metadata=metadata,
        )
        await _maybe_await(
            await asyncio.to_thread(trace_service.log_request, trace_data)
        )
    except Exception:
        logger.exception("Failed to log %s gateway trace", capability)


def _embedding_query_text(texts: list[str]) -> str:
    if len(texts) == 1:
        return texts[0]
    return json.dumps(texts, ensure_ascii=False)


async def create_embeddings(
    payload: EmbeddingsRequest,
    http_request: Request,
    *,
    inference_client: InferenceClient,
    quota_service: LlmQuotaService | None,
    trace_service,
    usage_service: LlmUsageService | None,
) -> EmbeddingsResponse:
    texts = [payload.input] if isinstance(payload.input, str) else list(payload.input)
    resolved_model = _resolve_model(
        payload.model,
        configured=(
            config.INFERENCE_EMBED_MODEL,
            config.EMBEDDING_MODEL_NAME,
        ),
        pin=config.INFERENCE_EMBED_MODEL,
        aliases=_EMBEDDING_ALIASES,
    )
    served_fallback = (
        payload.model
        or config.INFERENCE_EMBED_MODEL
        or config.EMBEDDING_MODEL_NAME
        or "embed"
    )
    start_time = time.perf_counter()

    try:
        if hasattr(inference_client, "embed_response"):
            raw = await _call_inference(
                inference_client.embed_response,
                texts,
                model=resolved_model,
                dimensions=payload.dimensions,
            )
        else:  # lightweight test doubles that only implement the cache API
            vectors = await _call_inference(
                inference_client.embed, texts, model=resolved_model
            )
            if payload.dimensions is not None and vectors:
                got = len(vectors[0])
                if got != payload.dimensions:
                    raise InferenceRequestError(
                        f"dimension_mismatch: requested {payload.dimensions}, available {got}"
                    )
            tokens = _estimate_tokens(texts)
            raw = {
                "object": "list",
                "model": resolved_model or served_fallback,
                "data": [
                    {"object": "embedding", "index": index, "embedding": vector}
                    for index, vector in enumerate(vectors)
                ],
                "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
            }
        if not isinstance(raw, dict):
            raise InferenceUnavailable("embeddings response was not an object")
        items = raw.get("data")
        if not isinstance(items, list) or len(items) != len(texts):
            raise InferenceUnavailable(
                f"embeddings response had {len(items or [])} vectors, expected {len(texts)}"
            )
        ordered = sorted(items, key=lambda item: int(item.get("index", 0)))
        data: list[EmbeddingData] = []
        dimensions = payload.dimensions
        for item in ordered:
            vector = [float(v) for v in item.get("embedding", [])]
            if dimensions is None:
                dimensions = len(vector) or None
            data.append(
                EmbeddingData(
                    index=int(item.get("index", 0)),
                    embedding=_encode_vector(vector, payload.encoding_format),
                )
            )
        served_model = str(
            raw.get("model")
            or resolved_model
            or config.INFERENCE_EMBED_MODEL
            or config.EMBEDDING_MODEL_NAME
            or "embed"
        )
        usage_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        prompt_tokens = int(usage_raw.get("prompt_tokens") or 0)
        total_tokens = int(usage_raw.get("total_tokens") or prompt_tokens or 0)
        if total_tokens <= 0 and texts:
            prompt_tokens = total_tokens = _estimate_tokens(texts)
        if prompt_tokens <= 0:
            prompt_tokens = total_tokens
    except HTTPException:
        raise
    except Exception as exc:
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        await _record(
            http_request=http_request,
            request_model=payload.model,
            served_model=served_fallback,
            capability="embeddings",
            routing_decision=RoutingDecision.EMBEDDINGS,
            query_text=_embedding_query_text(texts),
            response_text=None,
            input_text=_embedding_query_text(texts),
            output_text=None,
            prompt_tokens=0,
            total_tokens=0,
            extra_metadata={"dimensions": payload.dimensions},
            latency_ms=latency_ms,
            status_code=400 if isinstance(exc, InferenceRequestError) else 503,
            is_success=False,
            error_message=str(exc),
            metadata=payload.metadata,
            quota_service=quota_service,
            trace_service=trace_service,
            usage_service=usage_service,
        )
        if isinstance(exc, InferenceError):
            raise _error_detail(exc, "embeddings") from exc
        logger.exception("Unexpected embeddings failure")
        raise _error_detail(InferenceUnavailable(str(exc)), "embeddings") from exc

    latency_ms = int((time.perf_counter() - start_time) * 1000)
    response = EmbeddingsResponse(
        data=data,
        model=served_model,
        usage=EmbeddingUsage(prompt_tokens=prompt_tokens, total_tokens=total_tokens),
    )
    await _record(
        http_request=http_request,
        request_model=payload.model,
        served_model=served_model,
        capability="embeddings",
        routing_decision=RoutingDecision.EMBEDDINGS,
        query_text=_embedding_query_text(texts),
        response_text=f"embeddings: {len(data)} x {dimensions or 0}",
        input_text=_embedding_query_text(texts),
        output_text=None,
        prompt_tokens=prompt_tokens,
        total_tokens=total_tokens,
        extra_metadata={
            "dimensions": dimensions,
            "inputs": len(texts),
            "encoding_format": payload.encoding_format,
            "requested_model": payload.model,
        },
        latency_ms=latency_ms,
        status_code=200,
        is_success=True,
        error_message=None,
        metadata=payload.metadata,
        quota_service=quota_service,
        trace_service=trace_service,
        usage_service=usage_service,
    )
    return response


async def create_rerank(
    payload: RerankRequest,
    http_request: Request,
    *,
    inference_client: InferenceClient,
    quota_service: LlmQuotaService | None,
    trace_service,
    usage_service: LlmUsageService | None,
) -> RerankResponse:
    documents = list(payload.documents or [])
    resolved_model = _resolve_model(
        payload.model,
        configured=(
            config.INFERENCE_RERANK_MODEL,
            config.RERANKER_MODEL_NAME,
        ),
        pin=config.INFERENCE_RERANK_MODEL,
        aliases=_RERANK_ALIASES,
    )
    served_fallback = (
        payload.model
        or config.INFERENCE_RERANK_MODEL
        or config.RERANKER_MODEL_NAME
        or "rerank"
    )
    token_estimate = len(payload.query.split()) + _estimate_tokens(documents)
    start_time = time.perf_counter()

    try:
        if hasattr(inference_client, "rerank_response"):
            raw = await _call_inference(
                inference_client.rerank_response,
                payload.query,
                documents,
                model=resolved_model,
                top_n=payload.top_n,
                return_documents=payload.return_documents,
            )
        else:  # lightweight test doubles that only implement the cache API
            scores = await _call_inference(
                inference_client.rerank,
                payload.query,
                documents,
                model=resolved_model,
            )
            if len(scores) != len(documents):
                raise InferenceUnavailable(
                    f"rerank response had {len(scores)} scores, expected {len(documents)}"
                )
            raw = {
                "results": [
                    {
                        "index": index,
                        "score": _sigmoid(float(score)),
                        "score_raw": float(score),
                    }
                    for index, score in enumerate(scores)
                ],
                "meta": {
                    "model": resolved_model or served_fallback,
                    "billed_units": {"documents": len(documents)},
                },
            }
        if not isinstance(raw, dict):
            raise InferenceUnavailable("rerank response was not an object")
        raw_results = raw.get("results")
        if not isinstance(raw_results, list):
            raise InferenceUnavailable("rerank response had no results list")
        converted: list[RerankResult] = []
        for item in raw_results:
            if not isinstance(item, dict):
                raise InferenceUnavailable("rerank result was not an object")
            index = int(item.get("index", -1))
            if not 0 <= index < len(documents):
                raise InferenceUnavailable(f"rerank index {index} out of range")
            raw_score = item.get("score_raw")
            normalized = item.get("score")
            if normalized is None and raw_score is not None:
                normalized = _sigmoid(float(raw_score))
            if normalized is None:
                normalized = float(item.get("relevance_score") or 0.0)
            relevance = float(item.get("relevance_score", normalized))
            document = None
            if payload.return_documents:
                doc = item.get("document")
                if isinstance(doc, dict) and isinstance(doc.get("text"), str):
                    text = doc["text"]
                else:
                    text = documents[index]
                document = {"text": text}
            entry = RerankResult(
                index=index,
                relevance_score=relevance,
                score=float(normalized),
                score_raw=float(raw_score) if raw_score is not None else None,
                document=document,
            )
            converted.append(entry)
        converted.sort(key=lambda result: result.relevance_score, reverse=True)
        if payload.top_n is not None:
            converted = converted[: payload.top_n]

        meta_raw = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
        meta = dict(meta_raw)
        served_model = str(
            meta.get("model")
            or raw.get("model")
            or resolved_model
            or config.INFERENCE_RERANK_MODEL
            or config.RERANKER_MODEL_NAME
            or "rerank"
        )
        meta["model"] = served_model
        billed = dict(meta.get("billed_units") or {})
        billed.setdefault("documents", len(documents))
        billed.setdefault("search_units", 1)
        meta["billed_units"] = billed
        usage_raw = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        total_tokens = int(usage_raw.get("total_tokens") or 0)
        if total_tokens <= 0:
            total_tokens = token_estimate
        prompt_tokens = int(usage_raw.get("prompt_tokens") or total_tokens)
    except HTTPException:
        raise
    except Exception as exc:
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        await _record(
            http_request=http_request,
            request_model=payload.model,
            served_model=served_fallback,
            capability="rerank",
            routing_decision=RoutingDecision.RERANK,
            query_text=payload.query,
            response_text=None,
            input_text=payload.query,
            output_text=None,
            prompt_tokens=0,
            total_tokens=0,
            extra_metadata={"documents": len(documents)},
            latency_ms=latency_ms,
            status_code=400 if isinstance(exc, InferenceRequestError) else 503,
            is_success=False,
            error_message=str(exc),
            metadata=payload.metadata,
            quota_service=quota_service,
            trace_service=trace_service,
            usage_service=usage_service,
        )
        if isinstance(exc, InferenceError):
            raise _error_detail(exc, "rerank") from exc
        logger.exception("Unexpected rerank failure")
        raise _error_detail(InferenceUnavailable(str(exc)), "rerank") from exc

    latency_ms = int((time.perf_counter() - start_time) * 1000)
    response = RerankResponse(
        id=f"rerank-{uuid.uuid4().hex[:24]}",
        model=served_model,
        results=converted,
        meta=meta,
        usage=RerankUsage(total_tokens=total_tokens, prompt_tokens=prompt_tokens),
    )
    await _record(
        http_request=http_request,
        request_model=payload.model,
        served_model=served_model,
        capability="rerank",
        routing_decision=RoutingDecision.RERANK,
        query_text=payload.query,
        response_text=json.dumps(
            [
                {"index": item.index, "relevance_score": item.relevance_score}
                for item in converted
            ],
            ensure_ascii=False,
        ),
        input_text=payload.query,
        output_text=None,
        prompt_tokens=prompt_tokens,
        total_tokens=total_tokens,
        extra_metadata={
            "documents": len(documents),
            "returned": len(converted),
            "top_n": payload.top_n,
            "return_documents": payload.return_documents,
            "requested_model": payload.model,
        },
        latency_ms=latency_ms,
        status_code=200,
        is_success=True,
        error_message=None,
        metadata=payload.metadata,
        quota_service=quota_service,
        trace_service=trace_service,
        usage_service=usage_service,
    )
    return response

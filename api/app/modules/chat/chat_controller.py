import asyncio
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.core.completion_headers import (
    apply_prompt_optimization_header,
    completion_headers,
    parse_timeout_budget,
)
from app.core.constants import CACHE_PREFER_INSTANT, EchoGateHeaders
from app.core.dependencies import get_llm_quota_service, get_llm_router_service
from app.core.error_classification import classify_provider_error
from app.core.error_envelopes import OPENAI_ERROR_RESPONSES
from app.core.guards import (
    api_key_auth_optional_guard,
    enforce_anonymous_provider_access,
    get_anonymous_bucket_id,
    llm_quota_guard,
    require_admin_scope,
    require_org_scope,
)
from app.core.responses import BaseAPIResponse
from app.core.rls import ANONYMOUS_TENANT
from app.core.routing_diagnostics import get_routing_diagnostics
from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
from app.modules.chat.chat_estimate_service import chat_estimate_service
from app.modules.chat.chat_schema import (
    SSE_DONE_EVENT,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatEstimateRequest,
    ChatEstimateResponse,
    apply_request_directives,
    format_sse_event,
)
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.llm_quota.llm_quota_schema import (
    CallerQuotaStatusResponse,
    QuotaWindow,
)
from app.modules.llm_quota.llm_quota_service import LlmQuotaService
from app.modules.tenant_policy.tenant_model_allowlist_service import (
    tenant_model_allowlist_service,
)
from app.modules.tenant_policy.tenant_policy_service import TenantPolicyService


class CacheSavePayload(BaseModel):
    request: ChatCompletionRequest
    response: ChatCompletionResponse
    # An operator seeding a specific tenant's cache. Without it the write would
    # land in the anonymous scope, because an admin key never establishes a
    # tenant identity for TenantContextMiddleware.
    tenant_id: str | None = None


logger = logging.getLogger(__name__)


def enforce_model_allowlist(
    http_request: Request, chat_req: ChatCompletionRequest
) -> None:
    """Reject requests for models outside the tenant's effective allowlist.

    Returns ``403`` with the allowed set so clients can see which models remain
    usable. Anonymous callers (no tenant) are not restricted here; anonymous
    provider access is handled by ``enforce_anonymous_provider_access``.
    """
    tenant_id = getattr(http_request.state, "tenant_id", None)
    if not tenant_id:
        return

    model = chat_req.model
    service = chat_req.service_name

    # Resolve the target model for alias requests: an alias is usable when at
    # least one of its targets is allowed.
    from app.modules.llm.model_registry import model_registry

    if model_registry.is_alias(model):
        targets = model_registry.get_alias_targets(model)
        if not targets:
            return
        # Alias service defaults to the first target's service if none given.
        if not service:
            service = targets[0].service
        allowed = any(
            tenant_model_allowlist_service.is_model_allowed(
                tenant_id, t.service, t.model
            )
            and model_registry.is_model_enabled(t.service, t.model)
            for t in targets
        )
        if allowed:
            return
    else:
        if not service:
            service = model_registry.get_service_for_model(model) or "ollama"
        if tenant_model_allowlist_service.is_model_allowed(tenant_id, service, model):
            return

    effective = tenant_model_allowlist_service.get_effective_model_set(tenant_id)
    allowed_for_service = sorted(
        effective.allowed_models.get(service.strip().lower(), [])
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "message": f"Model '{model}' is not allowed for tenant '{tenant_id}'.",
            "error_code": "model_not_allowed",
            "allowed_models": allowed_for_service,
        },
    )


api_v1_router = APIRouter(prefix="/api/v1/chat", tags=["Chat"])
cache_admin_router = APIRouter(prefix="/api/v1/chat", tags=["Chat"])

# The cache diagnostics below read (and, for cache-save, write) cache rows by
# tenant. They are operator tooling, not part of the tenant API surface: a
# tenant X-API-Key is not accepted and an anonymous caller cannot reach the
# shared anonymous cache scope through them.
RequireCacheRead = require_admin_scope("cache:read")
RequireCacheWrite = require_admin_scope("cache:write")


@api_v1_router.get(
    "/quota",
    response_model=CallerQuotaStatusResponse,
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
async def get_caller_quota(
    http_request: Request,
    provider: str | None = None,
    model: str | None = None,
    llm_quota_service: LlmQuotaService = Depends(get_llm_quota_service),
) -> CallerQuotaStatusResponse:
    """Caller-scoped RPM/TPM window snapshot without consuming a request."""
    api_key = getattr(http_request.state, "api_key", None)
    user = getattr(http_request.state, "user_id", None) or getattr(
        http_request.state, "user", None
    )
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    bucket_id = api_key or get_anonymous_bucket_id(http_request)
    snapshot = await llm_quota_service.peek_quota(
        api_key=api_key,
        provider=provider,
        model=model,
        user=user,
        tenant_id=tenant_id,
        bucket_id=bucket_id,
    )
    status = snapshot.status
    return CallerQuotaStatusResponse(
        scope="api_key" if api_key else "anonymous",
        provider=provider,
        model=model,
        uses_defaults=snapshot.uses_defaults,
        available=snapshot.available,
        rpm=QuotaWindow(
            limit=status.limit_requests,
            used=max(0, status.limit_requests - status.remaining_requests),
            remaining=status.remaining_requests,
            reset_seconds=status.reset_requests_seconds,
        ),
        tpm=QuotaWindow(
            limit=status.limit_tokens,
            used=max(0, status.limit_tokens - status.remaining_tokens),
            remaining=status.remaining_tokens,
            reset_seconds=status.reset_tokens_seconds,
        ),
    )


@api_v1_router.post(
    "/completions",
    response_model=ChatCompletionResponse,
    # Provider-native error bodies (OpenAI envelope) for SDK clients; see
    # app.core.error_envelopes.
    responses=OPENAI_ERROR_RESPONSES,
    # Auth runs before the quota guard so a bad key is rejected without
    # consuming a request from the rate-limit bucket. Anonymous access is an
    # intentional feature here: the optional guard authenticates a supplied
    # X-API-Key and lets a keyless request through as the "anonymous" tenant,
    # which then falls under the default quota limits.
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
        Depends(llm_quota_guard),
    ],
)
async def create_chat_completion(
    http_request: Request,
    request: ChatCompletionRequest,
    http_response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    llmRouterService: LlmRouterService = Depends(get_llm_router_service),
) -> ChatCompletionResponse | StreamingResponse:
    """
    Handle chat completions with semantic caching.
    """
    logger.info("Routing request to LLM Gateway...")
    _ = idempotency_key  # surfaced in OpenAPI; enforced by IdempotencyMiddleware

    if not request.user:
        # Fallback to the identity resolved from X-API-Key by the middleware.
        request.user = getattr(http_request.state, "user", None)
    request.user_id = getattr(http_request.state, "user_id", None)
    request.tenant_id = getattr(http_request.state, "tenant_id", None)
    request.session_id = request.session_id or http_request.headers.get(
        EchoGateHeaders.SESSION_ID
    )
    request.conversation_id = request.conversation_id or http_request.headers.get(
        EchoGateHeaders.CONVERSATION_ID
    )
    apply_request_directives(request, http_request.headers)
    policy_svc = getattr(llmRouterService, "tenant_policy_service", None)
    if isinstance(policy_svc, TenantPolicyService):
        await asyncio.to_thread(policy_svc.resolve_and_apply_once, request)
    enforce_anonymous_provider_access(http_request, request)
    enforce_model_allowlist(http_request, request)

    api_key = getattr(http_request.state, "api_key", None)

    timeout_budget_ms = parse_timeout_budget(http_request)
    apply_prompt_optimization_header(request, http_request)

    if request.stream:
        # `X-Cache-Prefer: instant` lets a caller that only wants the answer skip
        # SSE parsing entirely: a cache hit is returned as one JSON body. A miss
        # falls through to the normal upstream stream, and the lookups that just
        # missed are not repeated.
        cache_prefer = (
            (http_request.headers.get(EchoGateHeaders.CACHE_PREFER) or "")
            .strip()
            .lower()
        )
        skip_cache_lookup = False
        if request.cache_bypassed:
            skip_cache_lookup = True
        elif cache_prefer == CACHE_PREFER_INSTANT:
            instant_response = await llmRouterService.get_instant_cache_hit(
                request, api_key=api_key
            )
            if instant_response is not None:
                http_response.headers[EchoGateHeaders.CACHE] = "HIT"
                http_response.headers[EchoGateHeaders.GATEWAY_DEGRADATION] = (
                    getattr(instant_response, "_degradation_state", None) or "none"
                )
                instant_opt = getattr(
                    instant_response, "_prompt_optimization_result", None
                )
                if instant_opt and instant_opt.applied:
                    http_response.headers[EchoGateHeaders.PROMPT_OPTIMIZATION] = (
                        "applied"
                    )
                    http_response.headers[EchoGateHeaders.PROMPT_SAVINGS] = (
                        f"tokens={instant_opt.tokens_saved},chars={instant_opt.chars_saved}"
                    )
                instant_pii = getattr(instant_response, "_pii_scrubbing_result", None)
                if instant_pii and instant_pii.applied:
                    http_response.headers[EchoGateHeaders.PII_REDACTED] = (
                        instant_pii.to_header_value()
                    )
                instant_guard = getattr(instant_response, "_guardrail_result", None)
                if instant_guard and instant_guard.applied:
                    guard_header = instant_guard.to_header_value()
                    if guard_header:
                        http_response.headers[EchoGateHeaders.GUARDRAIL_STATUS] = (
                            guard_header
                        )
                return instant_response
            skip_cache_lookup = True

        if timeout_budget_ms is not None:
            stream_iter = llmRouterService.generate_stream(
                request,
                api_key=api_key,
                timeout_budget_ms=timeout_budget_ms,
                skip_cache_lookup=skip_cache_lookup,
            ).__aiter__()
        else:
            stream_iter = llmRouterService.generate_stream(
                request,
                api_key=api_key,
                skip_cache_lookup=skip_cache_lookup,
            ).__aiter__()

        first_chunk = None
        try:
            first_chunk = await stream_iter.__anext__()
        except StopAsyncIteration:
            pass

        async def sse_event_generator():
            try:
                if first_chunk is not None:
                    yield format_sse_event(first_chunk)
                async for chunk in stream_iter:
                    yield format_sse_event(chunk)
                yield SSE_DONE_EVENT
            except Exception as e:
                logger.error(f"Error during streaming completion: {e}")
                provider = request.service_name or "upstream"
                classified = classify_provider_error(e, provider)
                route_attempts = get_routing_diagnostics(e)
                error_payload = {
                    "error": {
                        "message": classified["message"],
                        "type": "server_error"
                        if classified["status_code"] >= 500
                        else "invalid_request_error",
                        "code": classified["status_code"],
                        "error_code": classified["error_code"],
                        "provider": classified["provider"],
                        **(
                            {"route_attempts": route_attempts} if route_attempts else {}
                        ),
                    }
                }
                yield format_sse_event(error_payload)
                yield SSE_DONE_EVENT

        stream_headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            EchoGateHeaders.ACCEL_BUFFERING: "no",
        }
        stream_headers.update(
            completion_headers(
                request=request,
                response=first_chunk,
                quota_status=getattr(http_request.state, "quota_status", None),
            )
        )

        return StreamingResponse(
            sse_event_generator(),
            media_type="text/event-stream",
            headers=stream_headers,
        )

    if timeout_budget_ms is not None:
        llm_response = await llmRouterService.generate_completion(
            request, api_key=api_key, timeout_budget_ms=timeout_budget_ms
        )
    else:
        llm_response = await llmRouterService.generate_completion(
            request, api_key=api_key
        )

    for name, value in completion_headers(
        request=request,
        response=llm_response,
        quota_status=getattr(http_request.state, "quota_status", None),
    ).items():
        http_response.headers[name] = value

    return llm_response


@api_v1_router.post(
    "/estimate",
    response_model=ChatEstimateResponse,
    # Same optional identity as the completions surface (anonymous is allowed),
    # but no quota guard: nothing is generated and no provider is called.
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
async def estimate_chat_cost(request: ChatEstimateRequest) -> ChatEstimateResponse:
    """Estimate prompt tokens and per-model dollar cost without calling a provider."""
    return chat_estimate_service.estimate(request)


@cache_admin_router.post(
    "/completions/semantic-search",
    response_model=BaseAPIResponse[dict],
)
async def semantic_search(
    http_request: Request,
    request: ChatCompletionRequest,
    tenant_id: str | None = None,
    identity: AdminKeyIdentity = Depends(RequireCacheRead),
    llmRouterService: LlmRouterService = Depends(get_llm_router_service),
) -> dict:
    """
    Test endpoint for semantic search only.

    Requires ``cache:read``. ``tenant_id`` targets a specific tenant's cache;
    omitting it inspects the anonymous scope, which is what an admin key
    resolves to.
    """
    if not request.user:
        request.user = getattr(http_request.state, "user", None)
    request.user_id = getattr(http_request.state, "user_id", None)
    request.tenant_id = tenant_id or getattr(http_request.state, "tenant_id", None)
    request.session_id = request.session_id or http_request.headers.get(
        EchoGateHeaders.SESSION_ID
    )
    request.conversation_id = request.conversation_id or http_request.headers.get(
        EchoGateHeaders.CONVERSATION_ID
    )
    apply_request_directives(request, http_request.headers)

    result = await llmRouterService.evaluate_semantic_cache(request)

    if result.get("intent"):
        result["intent"] = result["intent"].value

    logger.info(
        f"Semantic-search diagnostic: tenant={request.tenant_id} "
        f"admin_key={identity.key_id}"
    )
    return BaseAPIResponse.success_response(result)


@cache_admin_router.post(
    "/completions/exact-search",
    response_model=BaseAPIResponse[dict],
)
async def exact_search(
    http_request: Request,
    request: ChatCompletionRequest,
    tenant_id: str | None = None,
    identity: AdminKeyIdentity = Depends(RequireCacheRead),
    llmRouterService: LlmRouterService = Depends(get_llm_router_service),
) -> dict:
    """
    Test endpoint for exact search only.

    Requires ``cache:read``; ``tenant_id`` scopes the lookup to one tenant.
    """
    if not request.user:
        request.user = getattr(http_request.state, "user", None)
    request.user_id = getattr(http_request.state, "user_id", None)
    request.tenant_id = tenant_id or getattr(http_request.state, "tenant_id", None)
    request.session_id = request.session_id or http_request.headers.get(
        EchoGateHeaders.SESSION_ID
    )
    request.conversation_id = request.conversation_id or http_request.headers.get(
        EchoGateHeaders.CONVERSATION_ID
    )
    apply_request_directives(request, http_request.headers)

    payload, point_id = await llmRouterService.get_exact_match(request)
    logger.info(
        f"Exact-search diagnostic: tenant={request.tenant_id} "
        f"admin_key={identity.key_id}"
    )
    return BaseAPIResponse.success_response({"payload": payload, "point_id": point_id})


@cache_admin_router.post(
    "/completions/cache-save",
    response_model=BaseAPIResponse[dict],
)
async def cache_save(
    http_request: Request,
    payload: CacheSavePayload,
    identity: AdminKeyIdentity = Depends(RequireCacheWrite),
    llmRouterService: LlmRouterService = Depends(get_llm_router_service),
) -> dict:
    """
    Test endpoint to save cache directly.

    Requires ``cache:write``. Pass ``tenant_id`` in the body to seed a specific
    tenant; otherwise the entry lands in the anonymous scope.
    """
    request = payload.request
    response = payload.response

    if not request.user:
        request.user = getattr(http_request.state, "user", None)
    request.user_id = getattr(http_request.state, "user_id", None)
    request.tenant_id = payload.tenant_id or getattr(
        http_request.state, "tenant_id", None
    )
    request.session_id = request.session_id or http_request.headers.get(
        EchoGateHeaders.SESSION_ID
    )
    request.conversation_id = request.conversation_id or http_request.headers.get(
        EchoGateHeaders.CONVERSATION_ID
    )
    apply_request_directives(request, http_request.headers)

    point_id, _ = await llmRouterService.save_to_qdrant_cache(
        request=request, response=response
    )
    logger.info(
        f"Cache-save diagnostic: tenant={request.tenant_id} "
        f"point={point_id} admin_key={identity.key_id}"
    )
    return BaseAPIResponse.success_response({"point_id": point_id})

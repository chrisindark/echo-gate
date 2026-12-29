"""FastAPI controller for Anthropic Messages API (POST /api/v1/messages)."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse

from app.core.completion_headers import (
    apply_prompt_optimization_header,
    completion_headers,
    parse_timeout_budget,
)
from app.core.dependencies import get_llm_router_service
from app.core.error_envelopes import ANTHROPIC_ERROR_RESPONSES
from app.core.guards import (
    api_key_auth_optional_guard,
    enforce_anonymous_provider_access,
    llm_quota_guard,
    require_org_scope,
)
from app.modules.anthropic.anthropic_adapter import (
    normalize_anthropic_to_chat_request,
    normalize_chat_to_anthropic_response,
    transform_chat_stream_to_anthropic_sse,
)
from app.modules.anthropic.anthropic_schema import (
    AnthropicMessagesRequest,
    AnthropicMessagesResponse,
)
from app.modules.chat.chat_schema import apply_request_directives
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.tenant_policy.tenant_model_allowlist_service import (
    tenant_model_allowlist_service,
)
from app.modules.tenant_policy.tenant_policy_service import TenantPolicyService

logger = logging.getLogger(__name__)


def enforce_model_allowlist(http_request: Request, chat_req) -> None:
    """Reject requests for models outside the tenant's effective allowlist.

    Returns ``403`` with the allowed set so clients can see which models remain
    usable. Anonymous callers (no tenant) are not restricted here.
    """
    tenant_id = getattr(http_request.state, "tenant_id", None)
    if not tenant_id:
        return

    model = chat_req.model
    service = chat_req.service_name

    from app.modules.llm.model_registry import model_registry

    if model_registry.is_alias(model):
        targets = model_registry.get_alias_targets(model)
        if not targets:
            return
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


anthropic_router = APIRouter(tags=["Anthropic Messages"])


async def _handle_messages_request(
    request: AnthropicMessagesRequest,
    http_request: Request,
    http_response: Response,
    llm_router_service: LlmRouterService,
    x_api_key: str | None = None,
    idempotency_key: str | None = None,
):
    apply_prompt_optimization_header(request, http_request)
    apply_request_directives(request, http_request.headers)
    _ = idempotency_key  # surfaced in OpenAPI; enforced by IdempotencyMiddleware
    chat_req = normalize_anthropic_to_chat_request(request)
    chat_req.tenant_id = getattr(http_request.state, "tenant_id", None)
    chat_req.user_id = getattr(http_request.state, "user_id", None)
    policy_svc = getattr(llm_router_service, "tenant_policy_service", None)
    if isinstance(policy_svc, TenantPolicyService):
        await asyncio.to_thread(policy_svc.resolve_and_apply_once, chat_req)
    enforce_anonymous_provider_access(http_request, chat_req)
    enforce_model_allowlist(http_request, chat_req)
    api_key = x_api_key or getattr(http_request.state, "api_key", None)
    timeout_budget_ms = parse_timeout_budget(http_request)

    # Required response header for Anthropic clients
    http_response.headers["anthropic-version"] = "2023-06-01"

    if request.stream:
        if timeout_budget_ms is not None:
            stream_gen = llm_router_service.generate_stream(
                chat_req, api_key=api_key, timeout_budget_ms=timeout_budget_ms
            )
        else:
            stream_gen = llm_router_service.generate_stream(chat_req, api_key=api_key)

        stream_iter = stream_gen.__aiter__()
        first_chunk = None
        try:
            first_chunk = await stream_iter.__anext__()
        except StopAsyncIteration:
            pass

        async def _chained_chunks():
            if first_chunk is not None:
                yield first_chunk
            async for chunk in stream_iter:
                yield chunk

        sse_stream = transform_chat_stream_to_anthropic_sse(
            _chained_chunks(), model=request.model
        )
        stream_headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "anthropic-version": "2023-06-01",
        }
        stream_headers.update(
            completion_headers(
                request=chat_req,
                response=first_chunk,
                quota_status=getattr(http_request.state, "quota_status", None),
            )
        )
        return StreamingResponse(
            sse_stream,
            media_type="text/event-stream",
            headers=stream_headers,
        )

    if timeout_budget_ms is not None:
        response = await llm_router_service.generate_completion(
            chat_req, api_key=api_key, timeout_budget_ms=timeout_budget_ms
        )
    else:
        response = await llm_router_service.generate_completion(
            chat_req, api_key=api_key
        )

    for name, value in completion_headers(
        request=chat_req,
        response=response,
        quota_status=getattr(http_request.state, "quota_status", None),
    ).items():
        http_response.headers[name] = value

    return normalize_chat_to_anthropic_response(response)


@anthropic_router.post(
    "/api/v1/messages",
    response_model=AnthropicMessagesResponse,
    responses=ANTHROPIC_ERROR_RESPONSES,
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
        Depends(llm_quota_guard),
    ],
)
async def create_message(
    request: AnthropicMessagesRequest,
    http_request: Request,
    http_response: Response,
    x_api_key: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    llm_router_service: LlmRouterService = Depends(get_llm_router_service),
):
    """Anthropic Messages API endpoint."""
    return await _handle_messages_request(
        request,
        http_request,
        http_response,
        llm_router_service,
        x_api_key=x_api_key,
        idempotency_key=idempotency_key,
    )


@anthropic_router.post(
    "/v1/messages",
    response_model=AnthropicMessagesResponse,
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
        Depends(llm_quota_guard),
    ],
    include_in_schema=False,
)
async def create_message_v1_alias(
    request: AnthropicMessagesRequest,
    http_request: Request,
    http_response: Response,
    x_api_key: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    llm_router_service: LlmRouterService = Depends(get_llm_router_service),
):
    """Compatibility alias for SDKs using root base URLs."""
    return await _handle_messages_request(
        request,
        http_request,
        http_response,
        llm_router_service,
        x_api_key=x_api_key,
        idempotency_key=idempotency_key,
    )

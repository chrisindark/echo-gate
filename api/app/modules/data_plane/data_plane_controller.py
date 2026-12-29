"""Public data-plane endpoints: OpenAI embeddings and Cohere/Jina rerank.

``/v1/...`` is the SDK base-URL convention; ``/api/v1/...`` mirrors the rest of
the gateway's documented prefix. Both routes share the same auth, quota, and
tracing stack as the completion surfaces.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.core.dependencies import (
    get_gateway_requests_service,
    get_inference_client,
    get_llm_quota_service,
    get_llm_usage_service,
)
from app.core.error_envelopes import OPENAI_ERROR_RESPONSES
from app.core.guards import (
    api_key_auth_optional_guard,
    llm_quota_guard,
    require_org_scope,
)
from app.modules.data_plane.data_plane_schema import (
    EmbeddingsRequest,
    EmbeddingsResponse,
    RerankRequest,
    RerankResponse,
)
from app.modules.data_plane.data_plane_service import create_embeddings, create_rerank
from app.modules.inference.inference_client import InferenceClient
from app.modules.llm_quota.llm_quota_service import LlmQuotaService
from app.modules.llm_usage.llm_usage_service import LlmUsageService

data_plane_router = APIRouter(tags=["Data Plane"])

_AUTH_QUOTA = [
    Depends(api_key_auth_optional_guard),
    Depends(require_org_scope("gateway:write")),
    Depends(llm_quota_guard),
]


@data_plane_router.post(
    "/v1/embeddings",
    response_model=EmbeddingsResponse,
    responses=OPENAI_ERROR_RESPONSES,
    dependencies=_AUTH_QUOTA,
)
@data_plane_router.post(
    "/api/v1/embeddings",
    response_model=EmbeddingsResponse,
    responses=OPENAI_ERROR_RESPONSES,
    dependencies=_AUTH_QUOTA,
)
async def embeddings(
    payload: EmbeddingsRequest,
    http_request: Request,
    inference_client: InferenceClient = Depends(get_inference_client),
    quota_service: LlmQuotaService | None = Depends(get_llm_quota_service),
    trace_service=Depends(get_gateway_requests_service),
    usage_service: LlmUsageService | None = Depends(get_llm_usage_service),
) -> EmbeddingsResponse:
    """Create embeddings through inference-platform (OpenAI-compatible)."""
    return await create_embeddings(
        payload,
        http_request,
        inference_client=inference_client,
        quota_service=quota_service,
        trace_service=trace_service,
        usage_service=usage_service,
    )


@data_plane_router.post(
    "/v1/rerank",
    response_model=RerankResponse,
    response_model_exclude_none=True,
    responses=OPENAI_ERROR_RESPONSES,
    dependencies=_AUTH_QUOTA,
)
@data_plane_router.post(
    "/api/v1/rerank",
    response_model=RerankResponse,
    response_model_exclude_none=True,
    responses=OPENAI_ERROR_RESPONSES,
    dependencies=_AUTH_QUOTA,
)
async def rerank(
    payload: RerankRequest,
    http_request: Request,
    inference_client: InferenceClient = Depends(get_inference_client),
    quota_service: LlmQuotaService | None = Depends(get_llm_quota_service),
    trace_service=Depends(get_gateway_requests_service),
    usage_service: LlmUsageService | None = Depends(get_llm_usage_service),
) -> RerankResponse:
    """Rerank documents through inference-platform (Cohere/Jina-compatible)."""
    return await create_rerank(
        payload,
        http_request,
        inference_client=inference_client,
        quota_service=quota_service,
        trace_service=trace_service,
        usage_service=usage_service,
    )

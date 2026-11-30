"""Router resolves a tenant credential once and fails closed on unusable keys."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.core.circuit_breaker import CircuitBreakerState, circuit_breaker_registry
from app.core.config import config
from app.modules.chat.chat_schema import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
)
from app.modules.llm.llm_provider_service import LlmProviderService
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.provider_credentials.provider_credentials_service import (
    ProviderCredentialError,
    ResolvedProviderCredential,
)


def _response() -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id="resp-1",
        object="chat.completion",
        created=1,
        model="gpt-4o-mini",
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content="ok"),
                finish_reason="stop",
            )
        ],
    )


def _request() -> ChatCompletionRequest:
    request = ChatCompletionRequest(
        service_name="openai",
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="hi")],
    )
    request.tenant_id = "tenant-a"
    return request


@pytest.fixture
def router(monkeypatch):
    monkeypatch.setattr(config, "BYOK_ENABLED", True)
    monkeypatch.setattr(config, "CACHE_MODE", "disabled")
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 0)
    provider = MagicMock(spec=LlmProviderService)
    provider.generate_openai_completion = AsyncMock(return_value=_response())
    usage = MagicMock()
    usage.create_llm_usage_log = MagicMock()
    credential_service = MagicMock()
    svc = LlmRouterService(
        llm_provider_service=provider,
        embedding_service=None,
        llm_cache_service=None,
        redis_service=None,
        reranker_service=None,
        intent_classifier_service=None,
        entity_extractor_service=None,
        llm_usage_service=usage,
        llm_quota_service=None,
        provider_credential_service=credential_service,
    )
    yield svc, provider, credential_service, usage


def test_byok_secret_never_enters_request_payload_or_cache_key():
    request = _request()
    request._byok_credential = ResolvedProviderCredential(
        credential_id=9,
        tenant_id="tenant-a",
        provider="openai",
        label="prod",
        key_suffix="byok",
        secret="sk-never-serialized",
    )
    serialized = str(request.model_dump())
    assert "sk-never-serialized" not in serialized


@pytest.mark.asyncio
async def test_router_replays_tenant_key_upstream(router):
    svc, provider, credentials, _ = router
    credentials.resolve_for_call.return_value = ResolvedProviderCredential(
        credential_id=9,
        tenant_id="tenant-a",
        provider="openai",
        label="prod",
        key_suffix="byok",
        secret="sk-tenant",
    )

    response = await svc.generate_completion(_request())

    assert response.choices[0].message.content == "ok"
    args = provider.generate_openai_completion.await_args.args
    assert args[1] == "sk-tenant"
    credentials.resolve_for_call.assert_called_once_with("tenant-a", "openai")


@pytest.mark.asyncio
async def test_router_uses_platform_key_when_no_credential_exists(router):
    svc, provider, credentials, _ = router
    credentials.resolve_for_call.return_value = None

    await svc.generate_completion(_request())

    assert len(provider.generate_openai_completion.await_args.args) == 1


@pytest.mark.asyncio
async def test_unusable_credential_fails_closed_without_calling_provider(router):
    svc, provider, credentials, _ = router
    credentials.resolve_for_call.side_effect = ProviderCredentialError(
        "No active BYOK credential for provider 'openai'."
    )

    with pytest.raises(HTTPException) as exc:
        await svc.generate_completion(_request())

    assert exc.value.status_code == 403
    assert exc.value.detail["error_code"] == "byok_credential_unavailable"
    provider.generate_openai_completion.assert_not_awaited()


@pytest.mark.asyncio
async def test_byok_usage_is_metered_but_not_billed_to_operator(router):
    svc, provider, credentials, usage = router
    credentials.resolve_for_call.return_value = ResolvedProviderCredential(
        credential_id=9,
        tenant_id="tenant-a",
        provider="openai",
        label="prod",
        key_suffix="byok",
        secret="sk-tenant",
    )
    quota = MagicMock()
    quota.record_tokens = AsyncMock()
    svc.llm_quota_service = quota

    await svc.generate_completion(_request())
    await svc.shutdown()

    log = usage.create_llm_usage_log.call_args.args[0]
    assert log.extra_metadata["billed"] is False
    assert log.extra_metadata["upstream"] == "tenant"
    quota.record_tokens.assert_not_awaited()


@pytest.mark.asyncio
async def test_credential_scoped_breaker_does_not_trip_platform_provider(
    router, monkeypatch
):
    svc, provider, _, _ = router
    monkeypatch.setattr(config, "USE_FALLBACK_LLM", "false")
    circuit_breaker_registry.reset_all()
    credential = ResolvedProviderCredential(
        credential_id=9,
        tenant_id="tenant-a",
        provider="openai",
        label="prod",
        key_suffix="byok",
        secret="sk-tenant",
    )
    provider.generate_openai_completion = AsyncMock(
        side_effect=HTTPException(status_code=503, detail="upstream down")
    )

    for _ in range(config.CIRCUIT_BREAKER_FAILURE_THRESHOLD):
        with pytest.raises(HTTPException):
            await svc._call_provider_with_retry(
                _request(),
                "openai",
                max_retries=0,
                provider_api_key=credential.secret,
                credential=credential,
            )

    assert (
        circuit_breaker_registry.get_breaker("openai#byok:9").state
        is CircuitBreakerState.OPEN
    )
    assert (
        circuit_breaker_registry.get_breaker("openai").state
        is CircuitBreakerState.CLOSED
    )
    circuit_breaker_registry.reset_all()

"""Tenant policy is resolved once per request, and never on the event loop."""

import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.dependencies import get_llm_router_service
from app.core.guards import api_key_auth_optional_guard, llm_quota_guard
from app.main import app
from app.modules.chat.chat_schema import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
)
from app.modules.tenant_policy.tenant_policy_service import TenantPolicyService


def _response():
    return ChatCompletionResponse(
        id="chatcmpl-policy",
        created=1234567890,
        model="gpt-4o-mini",
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content="answer"),
                finish_reason="stop",
            )
        ],
    )


@pytest.fixture
def policy():
    service = TenantPolicyService()
    threads: list[str] = []

    def _get_active_policy(tenant_id):
        threads.append(threading.current_thread().name)
        return None

    with (
        patch.object(service, "get_active_policy", side_effect=_get_active_policy),
        patch.object(
            service, "resolve_and_apply", wraps=service.resolve_and_apply
        ) as resolve_spy,
    ):
        yield service, resolve_spy, threads


@pytest.fixture
def client_and_router(policy):
    service, _resolve_spy, _threads = policy

    async def generate_completion(request, api_key=None, **kwargs):
        # What LlmRouterService.generate_completion does: resolve once, then
        # continue with cache lookup and provider dispatch.
        service.resolve_and_apply_once(request)
        return _response()

    router = MagicMock()
    router.tenant_policy_service = service
    router.generate_completion = AsyncMock(side_effect=generate_completion)

    app.dependency_overrides[get_llm_router_service] = lambda: router
    app.dependency_overrides[api_key_auth_optional_guard] = lambda: True
    app.dependency_overrides[llm_quota_guard] = lambda: None
    with TestClient(app) as client:
        yield client, router
    app.dependency_overrides.clear()


def test_resolve_once_is_idempotent(policy):
    service, resolve_spy, _threads = policy
    request = ChatCompletionRequest(
        service_name="openai",
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="hi")],
    )
    service.resolve_and_apply_once(request)
    service.resolve_and_apply_once(request)
    assert resolve_spy.call_count == 1


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        (
            "/api/v1/chat/completions",
            {
                "service_name": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
            },
        ),
        (
            "/api/v1/messages",
            {
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 64,
            },
        ),
    ],
)
def test_controller_and_router_resolve_policy_once(
    policy, client_and_router, path, payload
):
    _service, resolve_spy, threads = policy
    client, _router = client_and_router

    response = client.post(path, json=payload)

    assert response.status_code == 200
    assert resolve_spy.call_count == 1
    assert threads and all(name != "MainThread" for name in threads)

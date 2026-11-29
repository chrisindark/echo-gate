"""The three completion surfaces must interpret and report headers identically."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.constants import EchoGateHeaders
from app.core.dependencies import get_llm_router_service
from app.core.guards import api_key_auth_optional_guard, llm_quota_guard
from app.main import app
from app.modules.chat.chat_schema import (
    ChatCompletionChunk,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    ChunkChoice,
    ChunkDelta,
    Usage,
)

HEADERS = {"X-EchoGate-Prompt-Optimization": "compress"}
BUDGET_HEADERS = {"X-Timeout-Budget-Ms": "5000"}


def _response():
    return ChatCompletionResponse(
        id="chatcmpl-parity",
        created=1234567890,
        model="gpt-4o-mini",
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content="answer"),
                finish_reason="stop",
            )
        ],
        usage=Usage(prompt_tokens=5, completion_tokens=2, total_tokens=7),
        cache_info={"matched": False},
    )


async def _cached_chunks():
    for content in (None, "from", " cache"):
        delta = (
            ChunkDelta(role="assistant")
            if content is None
            else ChunkDelta(content=content)
        )
        yield ChatCompletionChunk(
            id="chatcmpl-cache",
            created=1234567890,
            model="gpt-4o-mini",
            choices=[ChunkChoice(index=0, delta=delta, finish_reason=None)],
            cache_info={"cache_hit": True},
        )


@pytest.fixture
def surfaces():
    router = MagicMock()
    router.generate_completion = AsyncMock(return_value=_response())
    router.generate_stream = MagicMock(
        side_effect=lambda *args, **kwargs: _cached_chunks()
    )

    app.dependency_overrides[get_llm_router_service] = lambda: router
    app.dependency_overrides[api_key_auth_optional_guard] = lambda: True
    app.dependency_overrides[llm_quota_guard] = lambda: None

    with (
        patch(
            "app.modules.conversation.conversation_controller.ConversationService"
        ) as conversation_service,
        TestClient(app) as client,
    ):
        conversation_service.return_value.get_conversation.return_value = MagicMock()
        conversation_service.return_value.get_conversation_messages.return_value = []
        yield client, router

    app.dependency_overrides.clear()


def _chat(client, *, stream=False, headers=None):
    return client.post(
        "/api/v1/chat/completions",
        json={
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": stream,
        },
        headers=headers or {},
    )


def _messages(client, *, stream=False, headers=None):
    return client.post(
        "/api/v1/messages",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 64,
            "stream": stream,
        },
        headers=headers or {},
    )


def _conversation(client, *, stream=False, headers=None):
    return client.post(
        "/api/v1/conversations/conv-1/chat",
        json={
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "message": "hi",
            "stream": stream,
        },
        headers=headers or {},
    )


@pytest.mark.parametrize(
    ("call", "path"),
    [
        (_chat, "/api/v1/chat/completions"),
        (_messages, "/api/v1/messages"),
        (_conversation, "/api/v1/conversations/conv-1/chat"),
    ],
)
def test_compress_strategy_is_parsed_on_every_surface(surfaces, call, path):
    client, router = surfaces
    response = call(client, headers=HEADERS)
    assert response.status_code == 200
    sent_request = router.generate_completion.call_args.args[0]
    assert sent_request.prompt_optimization.compress is True


@pytest.mark.parametrize("call", [_chat, _messages, _conversation])
def test_streaming_reports_cache_hit_on_every_surface(surfaces, call):
    client, _router = surfaces
    response = call(client, stream=True)
    assert response.status_code == 200
    assert response.headers[EchoGateHeaders.CACHE] == "HIT"


@pytest.mark.parametrize("call", [_chat, _messages, _conversation])
def test_timeout_budget_reaches_the_router_on_every_surface(surfaces, call):
    client, router = surfaces
    response = call(client, headers=BUDGET_HEADERS)
    assert response.status_code == 200
    assert router.generate_completion.call_args.kwargs["timeout_budget_ms"] == 5000.0

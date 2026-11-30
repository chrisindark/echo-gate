"""A BYOK secret is replayed upstream and never mutates the shared facade."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.modules.chat.chat_schema import ChatCompletionRequest, ChatMessage
from app.modules.llm.providers.openai import OpenAIProvider


def _request() -> ChatCompletionRequest:
    return ChatCompletionRequest(
        service_name="openai",
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="hi")],
    )


@pytest.mark.asyncio
async def test_per_call_key_overrides_platform_key_in_authorization_header():
    provider = OpenAIProvider()
    provider.openai_api_key = "sk-platform-should-not-be-used"
    provider.openai_base_url = "https://api.openai.test/v1/chat/completions"

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    fake_response.json.return_value = {
        "id": "resp-1",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
    }

    with (
        patch("app.modules.llm.providers.openai.httpx.AsyncClient") as client_cls,
        patch(
            "app.modules.llm.providers.openai._prepare_openai_compatible_payload",
            return_value={},
        ),
    ):
        client = client_cls.return_value.__aenter__.return_value
        client.post = AsyncMock(return_value=fake_response)
        await provider.generate_openai_completion(_request(), "sk-tenant-byok")

    headers = client.post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer sk-tenant-byok"
    assert provider.openai_api_key == "sk-platform-should-not-be-used"


@pytest.mark.asyncio
async def test_no_per_call_key_keeps_platform_credential():
    provider = OpenAIProvider()
    provider.openai_api_key = "sk-platform"
    provider.openai_base_url = "https://api.openai.test/v1/chat/completions"

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    fake_response.json.return_value = {
        "id": "resp-1",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
    }

    with (
        patch("app.modules.llm.providers.openai.httpx.AsyncClient") as client_cls,
        patch(
            "app.modules.llm.providers.openai._prepare_openai_compatible_payload",
            return_value={},
        ),
    ):
        client = client_cls.return_value.__aenter__.return_value
        client.post = AsyncMock(return_value=fake_response)
        await provider.generate_openai_completion(_request())

    assert (
        client.post.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-platform"
    )

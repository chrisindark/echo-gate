"""BYOK material is redacted from events and upstream error passthrough."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException

from app.core.events import EVENT_BYOK_CREDENTIAL_CREATED, emit_event
from app.modules.chat.chat_schema import ChatCompletionRequest, ChatMessage
from app.modules.llm.providers.common import extract_http_error_detail, redact_secret
from app.modules.llm.providers.openai import OpenAIProvider


def test_redact_secret_removes_echoed_credential():
    assert (
        redact_secret("bad key sk-secret-123", "sk-secret-123") == "bad key [REDACTED]"
    )
    assert redact_secret("nothing to hide", "sk-secret-123") == "nothing to hide"


def test_upstream_error_detail_redacts_credential():
    response = MagicMock(spec=httpx.Response)
    response.json.return_value = {"error": {"message": "denied for sk-tenant-key"}}
    detail = extract_http_error_detail(response, "Upstream LLM error", "sk-tenant-key")
    assert "sk-tenant-key" not in detail
    assert "[REDACTED]" in detail


def test_byok_event_payload_drops_credential_shaped_keys():
    captured = []

    class Sink:
        def emit(self, event):
            captured.append(event)

    event = emit_event(
        EVENT_BYOK_CREDENTIAL_CREATED,
        {
            "tenant_id": "t1",
            "provider": "openai",
            "api_key": "sk-should-be-dropped",
            "provider_api_key": "sk-also-dropped",
            "key_suffix": "last4",
            "nested": {"secret": "sk-nested"},
        },
        sink=Sink(),
    )

    payload = event["payload"]
    assert payload["tenant_id"] == "t1"
    assert payload["key_suffix"] == "last4"
    assert "api_key" not in payload
    assert "provider_api_key" not in payload
    assert "secret" not in payload["nested"]


@pytest.mark.asyncio
async def test_upstream_error_echoing_key_is_not_returned_to_caller():
    provider = OpenAIProvider()
    provider.openai_api_key = "sk-platform"
    provider.openai_base_url = "https://api.openai.test/v1/chat/completions"
    request = ChatCompletionRequest(
        service_name="openai",
        model="gpt-4o-mini",
        messages=[ChatMessage(role="user", content="hi")],
    )

    error_response = MagicMock()
    error_response.status_code = 401
    error_response.json.return_value = {
        "error": {"message": "invalid key sk-tenant-byok"}
    }
    error_response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "401", request=MagicMock(), response=error_response
    )
    error_response.text = '{"error":{"message":"invalid key sk-tenant-byok"}}'

    with (
        patch("app.modules.llm.providers.openai.httpx.AsyncClient") as client_cls,
        patch(
            "app.modules.llm.providers.openai._prepare_openai_compatible_payload",
            return_value={},
        ),
    ):
        client = client_cls.return_value.__aenter__.return_value
        client.post = AsyncMock(return_value=error_response)
        with pytest.raises(HTTPException) as exc:
            await provider.generate_openai_completion(request, "sk-tenant-byok")

    assert "sk-tenant-byok" not in str(exc.value.detail)

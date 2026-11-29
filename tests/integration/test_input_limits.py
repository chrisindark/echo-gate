"""Oversized request fields are rejected before any provider or DB work."""

import pytest
from fastapi.testclient import TestClient

from app.core.config import (
    MAX_CACHE_TTL_SECONDS,
    MAX_CONVERSATION_MESSAGE_CHARS,
    MAX_CONVERSATION_TITLE_CHARS,
    MAX_PROMPT_CHARS,
)
from app.core.guards import api_key_auth_optional_guard, llm_quota_guard
from app.main import app


@pytest.fixture
def client():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides[api_key_auth_optional_guard] = lambda: True
    app.dependency_overrides[llm_quota_guard] = lambda: None
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


def test_chat_rejects_oversized_message(client):
    response = client.post(
        "/api/v1/chat/completions",
        json={
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "x" * (MAX_PROMPT_CHARS + 1)}],
        },
    )
    assert response.status_code == 422


def test_chat_rejects_oversized_cache_ttl(client):
    response = client.post(
        "/api/v1/chat/completions",
        json={
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "cache_ttl": MAX_CACHE_TTL_SECONDS + 1,
        },
    )
    assert response.status_code == 422


def test_messages_rejects_oversized_cache_ttl(client):
    response = client.post(
        "/api/v1/messages",
        json={
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 64,
            "cache_ttl": MAX_CACHE_TTL_SECONDS + 1,
        },
    )
    assert response.status_code == 422


def test_conversation_rejects_oversized_title(client):
    response = client.post(
        "/api/v1/conversations",
        json={"title": "t" * (MAX_CONVERSATION_TITLE_CHARS + 1)},
    )
    assert response.status_code == 422


def test_conversation_chat_rejects_oversized_message(client):
    response = client.post(
        "/api/v1/conversations/conv-1/chat",
        json={
            "service_name": "openai",
            "model": "gpt-4o-mini",
            "message": "x" * (MAX_CONVERSATION_MESSAGE_CHARS + 1),
        },
    )
    assert response.status_code == 422

"""Conversation feature and chat_in_conversation integration tests.

Tests the four core guarantees:
1. Identity and thread scope: tenant_id, user_id from request.state, and
   conversation_id are copied to ChatCompletionRequest before the LLM call.
2. Auth & Quota guards: api_key_auth_optional_guard and llm_quota_guard run,
   and api_key=state.api_key is passed through to generate_completion.
3. Per-user ownership: anonymous callers bucket on a stable caller fingerprint,
   authenticated callers resolve to their user, and other callers receive 404.
4. Atomic turn: provider call first, user+assistant messages persisted together
   in one transaction, conversation.updated_at touched, and content=None guarded.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.dependencies import get_llm_quota_service, get_llm_router_service
from app.core.middlewares import TenantContextMiddleware, UserMiddleware
from app.modules.api_keys.api_keys_service import ApiKeyIdentity, api_key_service
from app.modules.chat.chat_schema import (
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    Usage,
)
from app.modules.conversation.conversation_controller import (
    api_v1_router as conversation_router,
)
from app.modules.conversation.conversation_model import Conversation, Message
from app.modules.conversation.conversation_service import ConversationService


def _create_test_app():
    """Create a test FastAPI app with SQLite in-memory database and conversation routes."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    captured = {
        "calls": [],
        "quota_calls": [],
    }

    class StubRouter:
        def __init__(self):
            self.return_response = None
            self.raise_exception = None

        async def generate_completion(self, request, api_key=None):
            call_info = {
                "request": request,
                "tenant_id": request.tenant_id,
                "user_id": request.user_id,
                "user": request.user,
                "conversation_id": request.conversation_id,
                "messages": [(m.role, m.content) for m in request.messages],
                "api_key": api_key,
                "service_name": request.service_name,
                "model": request.model,
            }
            captured["calls"].append(call_info)

            if self.raise_exception:
                raise self.raise_exception

            if self.return_response is not None:
                return self.return_response

            return ChatCompletionResponse(
                id="chatcmpl-test",
                created=1234567890,
                model=request.model,
                choices=[
                    Choice(
                        index=0,
                        message=ChatMessage(
                            role="assistant", content="Assistant reply"
                        ),
                        finish_reason="stop",
                    )
                ],
                usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

        async def generate_stream(self, request, api_key=None, **kwargs):
            full_resp = await self.generate_completion(request, api_key)
            from app.modules.chat.chat_schema import response_to_stream_chunks

            for chunk in response_to_stream_chunks(full_resp):
                yield chunk

    class StubQuota:
        async def check_quota(self, **kwargs):
            captured["quota_calls"].append(kwargs)
            return True

    stub_router = StubRouter()
    stub_quota = StubQuota()

    app = FastAPI()
    app.add_middleware(UserMiddleware)
    app.add_middleware(TenantContextMiddleware)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_llm_router_service] = lambda: stub_router
    app.dependency_overrides[get_llm_quota_service] = lambda: stub_quota
    app.include_router(conversation_router)

    return app, captured, stub_router, TestingSessionLocal


# --- 1. Scope & Identity copying ---------------------------------------------


def test_chat_in_conversation_copies_identity_and_scope():
    """chat_in_conversation copies tenant_id, user_id, and conversation_id before LLM call."""
    app, captured, _, _ = _create_test_app()

    # Stub API key resolution
    real_resolve = api_key_service.resolve_api_key
    api_key_service.resolve_api_key = lambda key: (
        ApiKeyIdentity(api_key_id=1, tenant_id="acme_corp", user_id="alice_123")
        if key == "sk-valid-key"
        else None
    )

    try:
        with TestClient(app) as client:
            headers = {"X-API-Key": "sk-valid-key"}

            # Create conversation
            res = client.post(
                "/api/v1/conversations", json={"title": "Test Chat"}, headers=headers
            )
            assert res.status_code == 200, res.text
            conv_id = res.json()["response"]["id"]

            # Chat in conversation
            chat_res = client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={
                    "service_name": "ollama",
                    "model": "qwen3:8b",
                    "message": "Hello from Alice",
                },
                headers=headers,
            )
            assert chat_res.status_code == 200, chat_res.text

            assert len(captured["calls"]) == 1
            last_call = captured["calls"][-1]
            assert last_call["tenant_id"] == "acme_corp"
            assert last_call["user_id"] == "alice_123"
            assert last_call["user"] == "alice_123"
            assert last_call["conversation_id"] == conv_id
            assert last_call["api_key"] == "sk-valid-key"
            assert last_call["messages"] == [("user", "Hello from Alice")]
    finally:
        api_key_service.resolve_api_key = real_resolve


# --- 2. Auth & Quota guards --------------------------------------------------


def test_chat_in_conversation_rejects_invalid_api_key():
    """An invalid X-API-Key is rejected with 401 Unauthorized."""
    app, _, _, _ = _create_test_app()

    real_resolve = api_key_service.resolve_api_key
    api_key_service.resolve_api_key = lambda key: None

    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/v1/conversations/non-existent/chat",
                json={
                    "service_name": "ollama",
                    "model": "qwen3:8b",
                    "message": "test",
                },
                headers={"X-API-Key": "bad-key"},
            )
            assert res.status_code == 401
    finally:
        api_key_service.resolve_api_key = real_resolve


def test_chat_in_conversation_executes_quota_guard():
    """llm_quota_guard runs and receives caller bucket, tenant, provider, and model."""
    app, captured, _, _ = _create_test_app()

    with TestClient(app) as client:
        # Create anonymous conversation
        headers = {"X-Session-ID": "sess-quota-1"}
        res = client.post(
            "/api/v1/conversations", json={"title": "Quota Test"}, headers=headers
        )
        conv_id = res.json()["response"]["id"]

        chat_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "service_name": "ollama",
                "model": "qwen3:8b",
                "message": "Quota check",
            },
            headers=headers,
        )
        assert chat_res.status_code == 200, chat_res.text
        assert len(captured["quota_calls"]) >= 1
        quota_call = captured["quota_calls"][-1]
        assert quota_call["provider"] == "ollama"
        assert quota_call["model"] == "qwen3:8b"
        assert quota_call["tenant_id"] == "anonymous"
        assert quota_call["bucket_id"].startswith("anon:")


# --- 3. Per-user ownership and user resolution -------------------------------


def test_anonymous_user_isolation_by_session_and_404_for_other():
    """Anonymous callers bucket on client identity; one cannot access another's conversation."""
    app, _, _, _ = _create_test_app()

    with TestClient(app) as client:
        # Caller A
        res_a = client.post(
            "/api/v1/conversations",
            json={"title": "User A Chat"},
            headers={"X-Session-ID": "session-A"},
        )
        assert res_a.status_code == 200
        conv_a_id = res_a.json()["response"]["id"]

        # Caller B tries to access Conversation A -> 404
        get_b = client.get(
            f"/api/v1/conversations/{conv_a_id}",
            headers={"X-Session-ID": "session-B"},
        )
        assert get_b.status_code == 404

        # Caller B tries to chat in Conversation A -> 404
        chat_b = client.post(
            f"/api/v1/conversations/{conv_a_id}/chat",
            json={"model": "qwen3:8b", "message": "intrusion"},
            headers={"X-Session-ID": "session-B"},
        )
        assert chat_b.status_code == 404

        # Caller A can access Conversation A
        get_a = client.get(
            f"/api/v1/conversations/{conv_a_id}",
            headers={"X-Session-ID": "session-A"},
        )
        assert get_a.status_code == 200


def test_authenticated_cross_tenant_isolation():
    """Tenant A's user cannot access Tenant B's conversation (returns 404)."""
    app, _, _, _ = _create_test_app()

    def mock_resolve(key):
        if key == "key-tenant-a":
            return ApiKeyIdentity(api_key_id=1, tenant_id="tenant_a", user_id="user_1")
        if key == "key-tenant-b":
            return ApiKeyIdentity(api_key_id=2, tenant_id="tenant_b", user_id="user_1")
        return None

    real_resolve = api_key_service.resolve_api_key
    api_key_service.resolve_api_key = mock_resolve

    try:
        with TestClient(app) as client:
            # Create conv in Tenant A
            res = client.post(
                "/api/v1/conversations",
                json={"title": "Tenant A Chat"},
                headers={"X-API-Key": "key-tenant-a"},
            )
            conv_id = res.json()["response"]["id"]

            # Tenant B with same user_id tries to chat in Tenant A's conversation
            chat_res = client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={"model": "qwen3:8b", "message": "Cross tenant probe"},
                headers={"X-API-Key": "key-tenant-b"},
            )
            assert chat_res.status_code == 404
    finally:
        api_key_service.resolve_api_key = real_resolve


# --- 4. Atomic turn: provider first, single transaction, touch updated_at, guard content=None


def test_atomic_turn_successful_turn_updates_updated_at():
    """Provider call happens first, both user and assistant messages are saved, updated_at touched."""
    app, _, _, SessionLocal = _create_test_app()

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/conversations",
            json={"title": "Atomic Turn Test"},
            headers={"X-Session-ID": "sess-atomic-1"},
        )
        conv_id = res.json()["response"]["id"]

        # Backdate the conversation slightly to confirm updated_at changes
        with SessionLocal() as session:
            conv = session.query(Conversation).filter_by(id=conv_id).first()
            conv.updated_at = datetime.now(UTC) - timedelta(minutes=5)
            session.commit()
            old_updated_at = conv.updated_at

        # Execute chat
        chat_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "service_name": "ollama",
                "model": "qwen3:8b",
                "message": "What is 2+2?",
            },
            headers={"X-Session-ID": "sess-atomic-1"},
        )
        assert chat_res.status_code == 200, chat_res.text

        # Verify DB state
        with SessionLocal() as session:
            conv = session.query(Conversation).filter_by(id=conv_id).first()
            assert conv.updated_at > old_updated_at

            messages = (
                session.query(Message)
                .filter_by(conversation_id=conv_id)
                .order_by(Message.created_at)
                .all()
            )
            assert len(messages) == 2
            assert messages[0].role == "user"
            assert messages[0].content == "What is 2+2?"
            assert messages[1].role == "assistant"
            assert messages[1].content == "Assistant reply"


def test_atomic_turn_rolls_back_if_provider_call_fails():
    """If the LLM call fails, no user message is saved to the database."""
    app, _, stub_router, SessionLocal = _create_test_app()
    stub_router.raise_exception = RuntimeError("Provider down")

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/conversations",
            json={"title": "Failure Test"},
            headers={"X-Session-ID": "sess-fail"},
        )
        conv_id = res.json()["response"]["id"]

        # Attempt chat which will fail in provider
        with pytest.raises(RuntimeError, match="Provider down"):
            client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={
                    "service_name": "ollama",
                    "model": "qwen3:8b",
                    "message": "This will fail",
                },
                headers={"X-Session-ID": "sess-fail"},
            )

        # Confirm nothing was written to messages
        with SessionLocal() as session:
            messages = session.query(Message).filter_by(conversation_id=conv_id).all()
            assert len(messages) == 0


def test_guard_content_none_does_not_persist_or_crash():
    """If provider returns content=None, turn is not persisted and request does not crash."""
    app, _, stub_router, SessionLocal = _create_test_app()
    stub_router.return_response = ChatCompletionResponse(
        id="chatcmpl-none",
        created=1234567890,
        model="qwen3:8b",
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content=None),
                finish_reason="stop",
            )
        ],
    )

    with TestClient(app) as client:
        res = client.post(
            "/api/v1/conversations",
            json={"title": "Null Content Test"},
            headers={"X-Session-ID": "sess-null"},
        )
        conv_id = res.json()["response"]["id"]

        chat_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "service_name": "ollama",
                "model": "qwen3:8b",
                "message": "Prompt with null response",
            },
            headers={"X-Session-ID": "sess-null"},
        )
        assert chat_res.status_code == 200
        data = chat_res.json()["response"]
        assert data["choices"][0]["message"]["content"] is None

        # Verify no messages were persisted
        with SessionLocal() as session:
            messages = session.query(Message).filter_by(conversation_id=conv_id).all()
            assert len(messages) == 0


def test_multi_turn_history_accumulates():
    """Subsequent chat calls send full conversation history to the LLM."""
    app, captured, _, _ = _create_test_app()

    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-history"}
        res = client.post(
            "/api/v1/conversations", json={"title": "Multi Turn"}, headers=headers
        )
        conv_id = res.json()["response"]["id"]

        # Turn 1
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Turn 1 user"},
            headers=headers,
        )
        assert captured["calls"][-1]["messages"] == [("user", "Turn 1 user")]

        # Turn 2
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Turn 2 user"},
            headers=headers,
        )
        assert captured["calls"][-1]["messages"] == [
            ("user", "Turn 1 user"),
            ("assistant", "Assistant reply"),
            ("user", "Turn 2 user"),
        ]

        # Get conversation
        get_res = client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
        assert get_res.status_code == 200
        messages = get_res.json()["response"]["messages"]
        assert len(messages) == 4
        assert [m["content"] for m in messages] == [
            "Turn 1 user",
            "Assistant reply",
            "Turn 2 user",
            "Assistant reply",
        ]


# --- 5. Conversation Update, Delete & Streaming ------------------------------


def test_update_conversation_title():
    """PATCH /api/v1/conversations/{id} updates title."""
    app, _, _, _ = _create_test_app()

    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-update"}
        create_res = client.post(
            "/api/v1/conversations", json={"title": "Old Title"}, headers=headers
        )
        assert create_res.status_code == 200
        conv_id = create_res.json()["response"]["id"]

        patch_res = client.patch(
            f"/api/v1/conversations/{conv_id}",
            json={"title": "New Updated Title"},
            headers=headers,
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["response"]["title"] == "New Updated Title"

        # Verify via GET
        get_res = client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
        assert get_res.status_code == 200
        assert get_res.json()["response"]["title"] == "New Updated Title"


def test_update_conversation_not_found_or_forbidden():
    """PATCH returns 404 for non-existent or other caller's conversation."""
    app, _, _, _ = _create_test_app()

    with TestClient(app) as client:
        # Caller A creates a conversation
        create_res = client.post(
            "/api/v1/conversations",
            json={"title": "User A Title"},
            headers={"X-Session-ID": "caller-a"},
        )
        conv_id = create_res.json()["response"]["id"]

        # Caller B tries to patch Caller A's conversation
        patch_res = client.patch(
            f"/api/v1/conversations/{conv_id}",
            json={"title": "Malicious Title"},
            headers={"X-Session-ID": "caller-b"},
        )
        assert patch_res.status_code == 404


def test_delete_conversation_and_cascade_messages():
    """DELETE /api/v1/conversations/{id} deletes conversation and cascades messages."""
    app, _, _, SessionLocal = _create_test_app()

    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-delete"}
        create_res = client.post(
            "/api/v1/conversations", json={"title": "To Delete"}, headers=headers
        )
        conv_id = create_res.json()["response"]["id"]

        # Post a chat turn so messages exist
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Message to be deleted"},
            headers=headers,
        )

        with SessionLocal() as session:
            assert (
                session.query(Message).filter_by(conversation_id=conv_id).count() == 2
            )

        # Delete conversation
        del_res = client.delete(f"/api/v1/conversations/{conv_id}", headers=headers)
        assert del_res.status_code == 200
        assert del_res.json()["response"]["deleted"] is True
        assert del_res.json()["response"]["id"] == conv_id

        # Verify conversation and cascaded messages are gone
        with SessionLocal() as session:
            assert session.query(Conversation).filter_by(id=conv_id).first() is None
            assert (
                session.query(Message).filter_by(conversation_id=conv_id).count() == 0
            )

        # Confirm GET returns 404
        get_res = client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
        assert get_res.status_code == 404


def test_delete_conversation_not_found_or_forbidden():
    """DELETE returns 404 for non-existent or other caller's conversation."""
    app, _, _, _ = _create_test_app()

    with TestClient(app) as client:
        create_res = client.post(
            "/api/v1/conversations",
            json={"title": "User A Title"},
            headers={"X-Session-ID": "caller-a"},
        )
        conv_id = create_res.json()["response"]["id"]

        del_res = client.delete(
            f"/api/v1/conversations/{conv_id}",
            headers={"X-Session-ID": "caller-b"},
        )
        assert del_res.status_code == 404


def test_chat_in_conversation_streaming():
    """POST /api/v1/conversations/{id}/chat with stream=True streams SSE and persists turn."""
    app, captured, _, SessionLocal = _create_test_app()

    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-stream"}
        create_res = client.post(
            "/api/v1/conversations", json={"title": "Streaming Chat"}, headers=headers
        )
        conv_id = create_res.json()["response"]["id"]

        # Call streaming chat
        chat_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Stream this question",
                "stream": True,
            },
            headers=headers,
        )
        assert chat_res.status_code == 200
        assert "text/event-stream" in chat_res.headers.get("content-type", "")

        # Read streaming body
        body_text = chat_res.text
        assert "data: " in body_text
        assert "data: [DONE]" in body_text

        # Verify messages were atomically persisted to database
        with SessionLocal() as session:
            db_msgs = (
                session.query(Message)
                .filter_by(conversation_id=conv_id)
                .order_by(Message.created_at)
                .all()
            )
            assert len(db_msgs) == 2
            assert db_msgs[0].role == "user"
            assert db_msgs[0].content == "Stream this question"
            assert db_msgs[1].role == "assistant"
            assert db_msgs[1].content == "Assistant reply"


def test_chat_in_conversation_streaming_releases_db_transaction_before_stream():
    """Streaming chat_in_conversation ends the read transaction before calling the LLM stream."""
    app, _, _, SessionLocal = _create_test_app()
    rollback_events: list[bool] = []

    def tracking_override_get_db():
        db = SessionLocal()
        orig_rollback = db.rollback

        def wrapped_rollback():
            rollback_events.append(True)
            return orig_rollback()

        db.rollback = wrapped_rollback  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = tracking_override_get_db

    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-release-tx"}
        create_res = client.post(
            "/api/v1/conversations", json={"title": "TX Release"}, headers=headers
        )
        conv_id = create_res.json()["response"]["id"]
        rollback_events.clear()

        chat_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "what is vercel",
                "stream": True,
                "prompt_optimization": True,
            },
            headers=headers,
        )
        assert chat_res.status_code == 200
        assert "data: [DONE]" in chat_res.text
        assert len(rollback_events) >= 1


def test_chat_in_conversation_non_streaming_releases_db_transaction_before_llm():
    """Non-streaming chat must not hold a pooled connection across the provider call."""
    app, _captured, router, SessionLocal = _create_test_app()
    events: list[str] = []

    def tracking_override_get_db():
        db = SessionLocal()
        orig_rollback = db.rollback

        def wrapped_rollback():
            events.append("rollback")
            return orig_rollback()

        db.rollback = wrapped_rollback  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.close()

    original_completion = router.generate_completion

    async def tracked_completion(*args, **kwargs):
        events.append("llm")
        return await original_completion(*args, **kwargs)

    router.generate_completion = tracked_completion
    app.dependency_overrides[get_db] = tracking_override_get_db

    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-nonstream-tx"}
        create_res = client.post(
            "/api/v1/conversations",
            json={"title": "TX Release NonStream"},
            headers=headers,
        )
        conv_id = create_res.json()["response"]["id"]
        events.clear()

        chat_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "hi", "stream": False},
            headers=headers,
        )
    assert chat_res.status_code == 200
    assert "rollback" in events and "llm" in events
    assert events.index("rollback") < events.index("llm")


def test_streaming_persists_turn_before_done_event():
    """A client must not see SSE DONE while the turn is still being written."""
    app, _captured, _router, _SessionLocal = _create_test_app()
    events: list[str] = []

    def fake_persist(**kwargs):
        events.append("persist")

    with patch(
        "app.modules.conversation.conversation_controller._persist_conversation_turn",
        side_effect=fake_persist,
    ):
        with TestClient(app) as client:
            headers = {"X-Session-ID": "sess-persist-order"}
            create_res = client.post(
                "/api/v1/conversations",
                json={"title": "Persist Order"},
                headers=headers,
            )
            conv_id = create_res.json()["response"]["id"]

            with client.stream(
                "POST",
                f"/api/v1/conversations/{conv_id}/chat",
                json={"model": "qwen3:8b", "message": "stream me", "stream": True},
                headers=headers,
            ) as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if "data: [DONE]" in line:
                        assert "persist" in events

    assert events == ["persist"]


def test_edit_and_replay_truncates_and_sends_prior_history_only():
    """Editing an earlier user message replays from that point and drops later turns."""
    app, captured, router, SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-replay-1"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Replay Thread"},
            headers=headers,
        ).json()["response"]["id"]

        # Turn 1
        assert (
            client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={"model": "qwen3:8b", "message": "First question"},
                headers=headers,
            ).status_code
            == 200
        )
        # Turn 2
        assert (
            client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={"model": "qwen3:8b", "message": "Second question"},
                headers=headers,
            ).status_code
            == 200
        )
        # Turn 3
        assert (
            client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={"model": "qwen3:8b", "message": "Third question"},
                headers=headers,
            ).status_code
            == 200
        )

        msgs = client.get(f"/api/v1/conversations/{conv_id}", headers=headers).json()[
            "response"
        ]["messages"]
        assert len(msgs) == 6
        turn2_user_id = msgs[2]["id"]

        # Edit Turn 2 and replay with a new reply
        router.return_response = ChatCompletionResponse(
            id="chatcmpl-replay",
            created=1234567891,
            model="qwen3:8b",
            choices=[
                Choice(
                    index=0,
                    message=ChatMessage(role="assistant", content="Replayed reply"),
                    finish_reason="stop",
                )
            ],
            usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )
        replay_res = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Edited second question",
                "replace_from_message_id": turn2_user_id,
            },
            headers={**headers, "X-EchoGate-Cache": "bypass"},
        )
        assert replay_res.status_code == 200

        # Only Turn 1 + edited Turn 2 prompt should be sent to the LLM
        sent = captured["calls"][-1]["messages"]
        assert sent == [
            ("user", "First question"),
            ("assistant", "Assistant reply"),
            ("user", "Edited second question"),
        ]
        assert captured["calls"][-1]["request"].cache_bypassed is True

        # DB now has exactly 4 messages (Turn 1 + edited Turn 2)
        after_msgs = client.get(
            f"/api/v1/conversations/{conv_id}", headers=headers
        ).json()["response"]["messages"]
        assert [(m["role"], m["content"]) for m in after_msgs] == [
            ("user", "First question"),
            ("assistant", "Assistant reply"),
            ("user", "Edited second question"),
            ("assistant", "Replayed reply"),
        ]


def test_edit_and_replay_failure_preserves_existing_history():
    """If the replay fails upstream, existing messages must remain untouched."""
    app, _captured, router, _SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-replay-fail"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Replay Fail"},
            headers=headers,
        ).json()["response"]["id"]

        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Original prompt"},
            headers=headers,
        )
        before_msgs = client.get(
            f"/api/v1/conversations/{conv_id}", headers=headers
        ).json()["response"]["messages"]
        assert len(before_msgs) == 2

        router.raise_exception = RuntimeError("All providers down")
        with pytest.raises(RuntimeError, match="All providers down"):
            client.post(
                f"/api/v1/conversations/{conv_id}/chat",
                json={
                    "model": "qwen3:8b",
                    "message": "Edited prompt",
                    "replace_from_message_id": before_msgs[0]["id"],
                },
                headers=headers,
            )

        after_msgs = client.get(
            f"/api/v1/conversations/{conv_id}", headers=headers
        ).json()["response"]["messages"]
        assert after_msgs == before_msgs


def test_edit_and_replay_streaming_replaces_atomically():
    """Streaming replay replaces the target turn and later turns before [DONE]."""
    app, captured, router, _SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-replay-stream"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Stream Replay"},
            headers=headers,
        ).json()["response"]["id"]

        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Turn 1"},
            headers=headers,
        )
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Turn 2"},
            headers=headers,
        )
        msgs = client.get(f"/api/v1/conversations/{conv_id}", headers=headers).json()[
            "response"
        ]["messages"]
        assert len(msgs) == 4

        router.return_response = ChatCompletionResponse(
            id="chatcmpl-stream-replay",
            created=1234567892,
            model="qwen3:8b",
            choices=[
                Choice(
                    index=0,
                    message=ChatMessage(
                        role="assistant", content="Streamed replacement"
                    ),
                    finish_reason="stop",
                )
            ],
            usage=Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )
        with client.stream(
            "POST",
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Turn 1 edited",
                "stream": True,
                "replace_from_message_id": msgs[0]["id"],
            },
            headers={**headers, "X-EchoGate-Cache": "bypass"},
        ) as resp:
            assert resp.status_code == 200
            _ = list(resp.iter_lines())

        assert captured["calls"][-1]["messages"] == [("user", "Turn 1 edited")]
        after_msgs = client.get(
            f"/api/v1/conversations/{conv_id}", headers=headers
        ).json()["response"]["messages"]
        assert [(m["role"], m["content"]) for m in after_msgs] == [
            ("user", "Turn 1 edited"),
            ("assistant", "Streamed replacement"),
        ]


def test_edit_and_replay_validation_errors_and_isolation():
    """Missing target -> 404, assistant target -> 400, other caller -> 404."""
    app, _captured, _router, _SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers_a = {"X-Session-ID": "sess-owner-a"}
        headers_b = {"X-Session-ID": "sess-owner-b"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Isolated"},
            headers=headers_a,
        ).json()["response"]["id"]

        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Hello"},
            headers=headers_a,
        )
        msgs = client.get(f"/api/v1/conversations/{conv_id}", headers=headers_a).json()[
            "response"
        ]["messages"]
        user_id_msg = msgs[0]["id"]
        assistant_id_msg = msgs[1]["id"]

        # Missing message ID -> 404
        res_missing = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Edited",
                "replace_from_message_id": "does-not-exist",
            },
            headers=headers_a,
        )
        assert res_missing.status_code == 404

        # Assistant message ID -> 400
        res_role = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Edited",
                "replace_from_message_id": assistant_id_msg,
            },
            headers=headers_a,
        )
        assert res_role.status_code == 400

        # Other caller -> 404
        res_other = client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Hijack",
                "replace_from_message_id": user_id_msg,
            },
            headers=headers_b,
        )
        assert res_other.status_code == 404


def test_patch_assistant_message_endpoint():
    """PATCH updates assistant message text in place and rejects user messages / non-owners."""
    app, _captured, _router, _SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers_a = {"X-Session-ID": "sess-patch-a"}
        headers_b = {"X-Session-ID": "sess-patch-b"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Patch Test"},
            headers=headers_a,
        ).json()["response"]["id"]

        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Prompt"},
            headers=headers_a,
        )
        msgs = client.get(f"/api/v1/conversations/{conv_id}", headers=headers_a).json()[
            "response"
        ]["messages"]
        user_msg_id = msgs[0]["id"]
        assistant_msg_id = msgs[1]["id"]
        original_created_at = msgs[1]["created_at"]

        # Non-owner gets 404
        assert (
            client.patch(
                f"/api/v1/conversations/{conv_id}/messages/{assistant_msg_id}",
                json={"content": "Tampered"},
                headers=headers_b,
            ).status_code
            == 404
        )

        # User message gets 400
        assert (
            client.patch(
                f"/api/v1/conversations/{conv_id}/messages/{user_msg_id}",
                json={"content": "Edited user"},
                headers=headers_a,
            ).status_code
            == 400
        )

        # Missing message gets 404
        assert (
            client.patch(
                f"/api/v1/conversations/{conv_id}/messages/missing-id",
                json={"content": "Nope"},
                headers=headers_a,
            ).status_code
            == 404
        )

        # Valid assistant edit succeeds and preserves created_at ordering
        patch_res = client.patch(
            f"/api/v1/conversations/{conv_id}/messages/{assistant_msg_id}",
            json={"content": "Corrected assistant reply"},
            headers=headers_a,
        )
        assert patch_res.status_code == 200
        body = patch_res.json()["response"]
        assert body["id"] == assistant_msg_id
        assert body["content"] == "Corrected assistant reply"
        assert body["created_at"] == original_created_at

        after_msgs = client.get(
            f"/api/v1/conversations/{conv_id}", headers=headers_a
        ).json()["response"]["messages"]
        assert [(m["role"], m["content"]) for m in after_msgs] == [
            ("user", "Prompt"),
            ("assistant", "Corrected assistant reply"),
        ]


def test_patch_assistant_message_rejects_blank_content():
    app, _captured, _router, _SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-patch-blank"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Blank Patch"},
            headers=headers,
        ).json()["response"]["id"]
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Prompt"},
            headers=headers,
        )
        msgs = client.get(f"/api/v1/conversations/{conv_id}", headers=headers).json()[
            "response"
        ]["messages"]
        res = client.patch(
            f"/api/v1/conversations/{conv_id}/messages/{msgs[1]['id']}",
            json={"content": "   \n  "},
            headers=headers,
        )
        assert res.status_code == 422


def test_record_turn_replace_missing_target_aborts_without_appending():
    app, _captured, _router, SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-replace-race"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Replace Race"},
            headers=headers,
        ).json()["response"]["id"]
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Original"},
            headers=headers,
        )

    with SessionLocal() as db:
        conv = db.query(Conversation).filter(Conversation.id == conv_id).first()
        assert conv is not None
        svc = ConversationService(db)
        before = svc.get_conversation_messages(conv_id)
        with pytest.raises(ValueError, match="not found"):
            svc.record_turn(
                conversation=conv,
                user_content="Edited",
                assistant_content="Reply",
                tenant_id=conv.tenant_id,
                user_id=conv.user_id,
                replace_from_message_id="missing-message-id",
            )
        db.rollback()
        after = svc.get_conversation_messages(conv_id)
        assert [(m.id, m.role, m.content) for m in after] == [
            (m.id, m.role, m.content) for m in before
        ]


def test_streaming_replay_failure_preserves_existing_history():
    """A mid-stream provider failure must not delete or replace stored turns."""
    app, _captured, router, _SessionLocal = _create_test_app()
    with TestClient(app) as client:
        headers = {"X-Session-ID": "sess-stream-fail-replay"}
        conv_id = client.post(
            "/api/v1/conversations",
            json={"title": "Stream Fail"},
            headers=headers,
        ).json()["response"]["id"]
        client.post(
            f"/api/v1/conversations/{conv_id}/chat",
            json={"model": "qwen3:8b", "message": "Keep me"},
            headers=headers,
        )
        before = client.get(f"/api/v1/conversations/{conv_id}", headers=headers).json()[
            "response"
        ]["messages"]
        assert len(before) == 2

        async def failing_stream(request, api_key=None, **kwargs):
            from app.modules.chat.chat_schema import response_to_stream_chunks

            full = await router.generate_completion(request, api_key)
            chunks = list(response_to_stream_chunks(full))
            yield chunks[0]
            raise RuntimeError("stream interrupted")

        router.generate_stream = failing_stream
        with client.stream(
            "POST",
            f"/api/v1/conversations/{conv_id}/chat",
            json={
                "model": "qwen3:8b",
                "message": "Replacement",
                "stream": True,
                "replace_from_message_id": before[0]["id"],
            },
            headers=headers,
        ) as resp:
            assert resp.status_code == 200
            body = "\n".join(resp.iter_lines())
        assert "error" in body.lower()

        after = client.get(f"/api/v1/conversations/{conv_id}", headers=headers).json()[
            "response"
        ]["messages"]
        assert after == before

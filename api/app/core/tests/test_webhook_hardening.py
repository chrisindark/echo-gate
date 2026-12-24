"""Webhook delivery hardening tests (Phase 7.5).

Pins:

* HMAC-SHA256 signatures over the exact body, with delivery id + timestamp
  headers and constant-time verification.
* Transient failures (5xx/429/transport) retry with bounded exponential backoff
  + jitter; permanent 4xx failures do not retry; exhausted deliveries are
  written to the dead-letter store.
* ``EVENTS_ENABLED`` still drops every delivery, including direct sink emits.
* Prompt/response fields and credential-shaped keys never enter the webhook
  body or a dead-letter row.
"""

from __future__ import annotations

import time
import urllib.error
import uuid
from unittest.mock import patch

import pytest

from app.core import events
from app.core.config import config
from app.modules.webhooks.webhook_dead_letter_model import WebhookDeadLetter


class _Resp:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


@pytest.fixture
def event_config(monkeypatch):
    for name, value in {
        "EVENTS_ENABLED": True,
        "EVENTS_WEBHOOK_SECRET": "whsec_test_secret",
        "EVENTS_WEBHOOK_MAX_ATTEMPTS": 4,
        "EVENTS_WEBHOOK_BACKOFF_BASE_SECONDS": 0.01,
        "EVENTS_WEBHOOK_BACKOFF_MAX_SECONDS": 60.0,
        "EVENTS_WEBHOOK_JITTER_RATIO": 0.0,
        "EVENTS_WEBHOOK_TIMEOUT_SECONDS": 1.0,
    }.items():
        monkeypatch.setattr(config, name, value)
    yield
    events.set_event_sink(None)


def _urlopen_request(call):
    return call.args[0]


# --- signatures -------------------------------------------------------------


def test_signed_delivery_headers_and_verification(event_config):
    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hooks/events"},
        sleep=lambda _delay: None,
    )
    with patch("urllib.request.urlopen", return_value=_Resp(200)) as urlopen:
        sink.emit({"type": "cache.miss", "payload": {"model": "gpt-4o-mini"}})

    request = _urlopen_request(urlopen.call_args)
    body = request.data
    signature = request.get_header("X-echogate-signature")
    delivery_id = request.get_header("X-echogate-delivery-id")
    timestamp = request.get_header("X-echogate-timestamp")

    assert signature.startswith("sha256=")
    assert delivery_id == request.get_header("X-echogate-delivery")
    uuid.UUID(delivery_id)
    assert timestamp.isdigit()
    assert abs(time.time() - int(timestamp)) < 60

    assert events.verify_signature("whsec_test_secret", body, signature) is True
    assert events.verify_signature("wrong-secret", body, signature) is False
    assert events.verify_signature("whsec_test_secret", body + b" ", signature) is False
    assert (
        events.verify_signature(
            "whsec_test_secret",
            body,
            signature,
            timestamp=timestamp,
            max_age_seconds=60,
        )
        is True
    )
    old_timestamp = str(int(time.time()) - 3600)
    assert (
        events.verify_signature(
            "whsec_test_secret",
            body,
            signature,
            timestamp=old_timestamp,
            max_age_seconds=60,
        )
        is False
    )


def test_unsigned_when_no_secret_is_configured(event_config, monkeypatch):
    monkeypatch.setattr(config, "EVENTS_WEBHOOK_SECRET", "")
    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook"},
        sleep=lambda _delay: None,
    )
    with patch("urllib.request.urlopen", return_value=_Resp(200)) as urlopen:
        sink.emit({"type": "cache.miss", "payload": {}})
    request = _urlopen_request(urlopen.call_args)
    assert request.get_header("X-echogate-signature") is None
    assert request.get_header("X-echogate-delivery-id")


# --- retry / backoff --------------------------------------------------------


def test_transient_failure_retries_with_exponential_jittered_backoff(event_config):
    sleeps: list[float] = []
    responses = [
        _Resp(500),
        urllib.error.HTTPError(
            "https://consumer.test/hook", 429, "rate limited", {}, None
        ),
        _Resp(200),
    ]
    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook"},
        max_attempts=4,
        backoff_base_seconds=1.0,
        backoff_max_seconds=60.0,
        jitter_ratio=0.5,
        sleep=sleeps.append,
        dead_letter_writer=lambda **kw: None,
    )
    with (
        patch("urllib.request.urlopen", side_effect=responses) as urlopen,
        patch("app.core.events.random.uniform", return_value=0.8) as uniform,
    ):
        sink.emit({"type": "cache.miss", "payload": {"a": 1}})

    assert urlopen.call_count == 3
    assert sleeps == pytest.approx([0.8, 1.6])
    # Same delivery id across retries so consumers can de-duplicate.
    ids = {
        call.args[0].get_header("X-echogate-delivery-id")
        for call in urlopen.call_args_list
    }
    assert len(ids) == 1
    assert uniform.call_count == 2


def test_exponential_delay_is_capped(event_config):
    with patch("app.core.events.random.uniform", return_value=1.0):
        assert (
            events.compute_retry_delay(
                0, base_seconds=1.0, max_seconds=5.0, jitter_ratio=0.5
            )
            == 1.0
        )
        assert (
            events.compute_retry_delay(
                1, base_seconds=1.0, max_seconds=5.0, jitter_ratio=0.5
            )
            == 2.0
        )
        assert (
            events.compute_retry_delay(
                2, base_seconds=1.0, max_seconds=5.0, jitter_ratio=0.5
            )
            == 4.0
        )
        assert (
            events.compute_retry_delay(
                3, base_seconds=1.0, max_seconds=5.0, jitter_ratio=0.5
            )
            == 5.0
        )
    with patch("app.core.events.random.uniform", return_value=0.5):
        assert (
            events.compute_retry_delay(
                0, base_seconds=1.0, max_seconds=5.0, jitter_ratio=0.5
            )
            == 0.5
        )


def test_exhausted_retries_dead_letter_with_sanitized_payload(event_config):
    sleeps: list[float] = []
    captured: dict = {}

    def writer(**kwargs):
        captured.update(kwargs)

    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook?token=hook-secret"},
        max_attempts=3,
        backoff_base_seconds=0.5,
        backoff_max_seconds=10.0,
        jitter_ratio=0.0,
        sleep=sleeps.append,
        dead_letter_writer=writer,
    )
    with (
        patch("urllib.request.urlopen", return_value=_Resp(503)) as urlopen,
        patch("app.core.events.random.uniform", return_value=1.0),
    ):
        sink.emit(
            {
                "type": "cache.miss",
                "payload": {
                    "model": "gpt-4o-mini",
                    "api_key": "sk-live-secret",
                    "prompt": "do not leak this prompt",
                },
            }
        )

    assert urlopen.call_count == 3
    assert sleeps == [0.5, 1.0]
    assert captured["attempts"] == 3
    assert captured["last_status_code"] == 503
    assert captured["last_error"] == "http 503"
    assert captured["event_type"] == "cache.miss"
    assert captured["delivery_id"]
    assert captured["payload"] == {"model": "gpt-4o-mini"}
    rendered = repr(captured)
    assert "sk-live-secret" not in rendered
    assert "do not leak this prompt" not in rendered


def test_permanent_4xx_does_not_retry_and_dead_letters(event_config):
    sleeps: list[float] = []
    captured: dict = {}

    def writer(**kwargs):
        captured.update(kwargs)

    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook"},
        max_attempts=4,
        sleep=sleeps.append,
        dead_letter_writer=writer,
    )
    with patch("urllib.request.urlopen", return_value=_Resp(400)) as urlopen:
        sink.emit({"type": "cache.miss", "payload": {}})

    assert urlopen.call_count == 1
    assert sleeps == []
    assert captured["attempts"] == 1
    assert captured["last_status_code"] == 400


def test_transport_errors_retry_until_success(event_config):
    sleeps: list[float] = []
    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook"},
        max_attempts=3,
        sleep=sleeps.append,
    )
    with patch(
        "urllib.request.urlopen",
        side_effect=[urllib.error.URLError("conn reset"), _Resp(200)],
    ) as urlopen:
        sink.emit({"type": "cache.miss", "payload": {}})
    assert urlopen.call_count == 2
    assert len(sleeps) == 1


def test_kill_switch_drops_direct_sink_delivery(event_config, monkeypatch):
    monkeypatch.setattr(config, "EVENTS_ENABLED", False)
    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook"}, sleep=lambda _delay: None
    )
    with patch("urllib.request.urlopen") as urlopen:
        sink.emit({"type": "cache.miss", "payload": {}})
    urlopen.assert_not_called()


# --- dead-letter persistence + inspection ----------------------------------


@pytest.fixture
def dlq_db(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.modules.webhooks.webhook_dead_letter_service import (
        webhook_dead_letter_service,
    )

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    WebhookDeadLetter.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(webhook_dead_letter_service, "_session_factory", factory)
    monkeypatch.setattr(webhook_dead_letter_service, "_db_session", None)
    yield engine
    engine.dispose()


def test_exhausted_delivery_persists_to_dead_letter_table(event_config, dlq_db):
    from app.modules.admin.admin_api_keys_service import AdminKeyIdentity
    from app.modules.webhooks.webhook_dead_letter_service import (
        webhook_dead_letter_service,
    )

    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/secret/hook?token=abc"},
        max_attempts=1,
        sleep=lambda _delay: None,
    )
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError("connection refused"),
    ):
        sink.emit(
            {
                "type": "cache.miss",
                "payload": {
                    "model": "gpt-4o-mini",
                    "api_key": "sk-secret",
                    "output_text": "private answer",
                },
            }
        )

    admin = AdminKeyIdentity(key_id=1, name="ops", scopes=frozenset({"webhooks:read"}))
    rows, total = webhook_dead_letter_service.list_dead_letters(admin)
    assert total == 1
    row = rows[0]
    assert row.event_type == "cache.miss"
    assert row.attempts == 1
    assert row.last_status_code is None
    assert "URLError" in row.last_error
    assert row.payload == {"model": "gpt-4o-mini"}
    assert "sk-secret" not in repr(row.event)
    assert "private answer" not in repr(row.event)
    # Destination origin only: path/query token material is not stored.
    assert row.webhook_url == "https://consumer.test"

    by_delivery, _ = webhook_dead_letter_service.list_dead_letters(
        admin, delivery_id=row.delivery_id
    )
    assert [r.id for r in by_delivery] == [row.id]
    assert webhook_dead_letter_service.get_dead_letter(admin, row.id).id == row.id


def test_dead_letter_list_requires_admin_identity(dlq_db):
    from app.modules.admin.admin_audit_log_service import (
        UnauthenticatedAdminAccessError,
    )
    from app.modules.webhooks.webhook_dead_letter_service import (
        webhook_dead_letter_service,
    )

    with pytest.raises(UnauthenticatedAdminAccessError):
        webhook_dead_letter_service.list_dead_letters("not-identity")


def test_dead_letter_http_inspection_and_scope(dlq_db, event_config, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.modules.admin.admin_api_keys_service import (
        AdminKeyIdentity,
        admin_api_key_service,
    )
    from app.modules.webhooks.webhook_dead_letter_service import (
        get_webhook_dead_letter_service,
        webhook_dead_letter_service,
    )

    # Seed one dead letter through the real sink.
    sink = events.WebhookEventSink(
        {"cache.miss": "https://consumer.test/hook"},
        max_attempts=1,
        sleep=lambda _: None,
    )
    with patch("urllib.request.urlopen", return_value=_Resp(500)):
        sink.emit({"type": "cache.miss", "payload": {"model": "gpt-4o-mini"}})

    identities = {
        "ega-hook": AdminKeyIdentity(
            key_id=7, name="hook-reader", scopes=frozenset({"webhooks:read"})
        ),
        "ega-quota": AdminKeyIdentity(
            key_id=8, name="quota", scopes=frozenset({"quota:read"})
        ),
    }
    monkeypatch.setattr(
        admin_api_key_service,
        "resolve_admin_key",
        lambda key: identities.get(key),
    )
    saved = dict(app.dependency_overrides)
    app.dependency_overrides[get_webhook_dead_letter_service] = lambda: (
        webhook_dead_letter_service
    )
    try:
        client = TestClient(app, raise_server_exceptions=False)
        assert client.get("/api/v1/admin/webhook-dead-letters/").status_code == 401
        assert (
            client.get(
                "/api/v1/admin/webhook-dead-letters/",
                headers={"X-Admin-Key": "ega-quota"},
            ).status_code
            == 403
        )
        ok = client.get(
            "/api/v1/admin/webhook-dead-letters/",
            headers={"X-Admin-Key": "ega-hook"},
        )
        assert ok.status_code == 200, ok.text
        body = ok.json()["response"]
        assert body["total"] == 1
        item = body["items"][0]
        assert item["event_type"] == "cache.miss"
        assert item["attempts"] == 1
        assert item["payload"] == {"model": "gpt-4o-mini"}
        detail = client.get(
            f"/api/v1/admin/webhook-dead-letters/{item['id']}",
            headers={"X-Admin-Key": "ega-hook"},
        )
        assert detail.status_code == 200
        assert detail.json()["response"]["id"] == item["id"]
        missing = client.get(
            "/api/v1/admin/webhook-dead-letters/99999",
            headers={"X-Admin-Key": "ega-hook"},
        )
        assert missing.status_code == 404
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)

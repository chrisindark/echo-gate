"""Event bus / webhook sink seam (Phase 4).

Typed events emitted from background-task paths, never the serving path:

    cache.miss, quota.exceeded, provider.failure, audit.failed

OSS default: ``WebhookEventSink`` POSTs to per-type webhook URLs from config
(``EVENTS_WEBHOOK_*``). No URL configured for an event type → that event is
dropped *before* any dispatch work happens, so an unconfigured deployment pays
nothing for this seam. Cloud overlay replaces the sink wholesale with a
Stripe/PagerDuty/Slack fan-out via ``set_event_sink()`` (see
docs/EXTENSION_SEAMS.md).

All dispatch is fail-open and off-path:

* emission never raises — a broken sink or webhook is logged and ignored;
* delivery is handed to Celery when the broker is online, otherwise run on a
  task/daemon thread, so a slow webhook can never add latency to a caller.

Webhook deliveries are signed with HMAC-SHA256 when ``EVENTS_WEBHOOK_SECRET`` is
configured, retry transient failures with bounded exponential backoff + jitter,
and persist exhausted/permanently rejected deliveries to ``webhook_dead_letters``
for admin inspection. ``EVENTS_ENABLED`` remains the kill switch.

Payloads are operational metadata only. Prompt and response text are never
included, and credential-shaped keys (``api_key``, ``authorization``, …) are
stripped recursively before an event reaches any sink.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from app.core.config import config

logger = logging.getLogger(__name__)

EVENT_CACHE_MISS = "cache.miss"
EVENT_QUOTA_EXCEEDED = "quota.exceeded"
EVENT_PROVIDER_FAILURE = "provider.failure"
EVENT_AUDIT_FAILED = "audit.failed"
EVENT_BYOK_CREDENTIAL_CREATED = "byok.credential.created"
EVENT_BYOK_CREDENTIAL_REVOKED = "byok.credential.revoked"
EVENT_BYOK_CREDENTIAL_USED = "byok.credential.used"

_KNOWN_EVENTS = frozenset(
    {
        EVENT_CACHE_MISS,
        EVENT_QUOTA_EXCEEDED,
        EVENT_PROVIDER_FAILURE,
        EVENT_AUDIT_FAILED,
        EVENT_BYOK_CREDENTIAL_CREATED,
        EVENT_BYOK_CREDENTIAL_REVOKED,
        EVENT_BYOK_CREDENTIAL_USED,
    }
)

#: Config attribute holding the webhook URL for each event type.
_WEBHOOK_CONFIG = {
    EVENT_CACHE_MISS: "EVENTS_WEBHOOK_CACHE_MISS",
    EVENT_QUOTA_EXCEEDED: "EVENTS_WEBHOOK_QUOTA_EXCEEDED",
    EVENT_PROVIDER_FAILURE: "EVENTS_WEBHOOK_PROVIDER_FAILURE",
    EVENT_AUDIT_FAILED: "EVENTS_WEBHOOK_AUDIT_FAILED",
    EVENT_BYOK_CREDENTIAL_CREATED: "EVENTS_WEBHOOK_BYOK_CREDENTIAL_CREATED",
    EVENT_BYOK_CREDENTIAL_REVOKED: "EVENTS_WEBHOOK_BYOK_CREDENTIAL_REVOKED",
    EVENT_BYOK_CREDENTIAL_USED: "EVENTS_WEBHOOK_BYOK_CREDENTIAL_USED",
}

#: Payload keys that must never leave the gateway, matched case-insensitively
#: at any depth. Deliberately an exact-name set: ``token_count`` or
#: ``total_tokens`` are metrics, not credentials.
_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "x-api-key",
        "authorization",
        "cookie",
        "password",
        "secret",
        "access_token",
        "refresh_token",
        "bearer",
        # BYOK additions: deny credential material at any payload depth.
        "provider_api_key",
        "provider_credential",
        "byok_secret",
        "credential_secret",
        "plaintext",
        "secret_value",
        "webhook_secret",
        "signing_secret",
        # Prompt/response text must never leave the gateway in an event body,
        # even if a future caller accidentally includes it in an ad-hoc event.
        "prompt",
        "prompt_text",
        "system_prompt",
        "user_prompt",
        "query",
        "query_text",
        "input",
        "input_text",
        "messages",
        "output",
        "output_text",
        "response",
        "response_text",
        "answer",
        "cached_answer",
        "fresh_answer",
        "completion",
        "content",
        "text",
    }
)

SIGNATURE_HEADER = "X-EchoGate-Signature"
DELIVERY_ID_HEADER = "X-EchoGate-Delivery-Id"
DELIVERY_HEADER = "X-EchoGate-Delivery"
TIMESTAMP_HEADER = "X-EchoGate-Timestamp"

_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429})


@runtime_checkable
class EventSink(Protocol):
    def emit(self, event: dict[str, Any]) -> None: ...


class NoopEventSink:
    def emit(self, event: dict[str, Any]) -> None:
        logger.debug("event: noop %s", event)


def compute_signature(secret: str, body: bytes) -> str:
    """Return ``sha256=<hex>`` HMAC-SHA256 over the exact request body."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(
    secret: str,
    body: bytes,
    signature: str,
    *,
    timestamp: str | None = None,
    max_age_seconds: int | None = None,
) -> bool:
    """Constant-time verification of ``X-EchoGate-Signature``.

    Accepts an optional ``sha256=`` prefix. When ``max_age_seconds`` is set,
    ``timestamp`` (``X-EchoGate-Timestamp``, Unix seconds) must also be within
    that window, giving consumers replay protection.
    """
    if not secret or not signature:
        return False
    provided = signature.strip()
    if provided.lower().startswith("sha256="):
        provided = provided.split("=", 1)[1].strip()
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided, expected):
        return False
    if max_age_seconds is not None:
        if timestamp is None:
            return False
        try:
            age = abs(time.time() - int(timestamp))
        except (TypeError, ValueError):
            return False
        if age > max_age_seconds:
            return False
    return True


def compute_retry_delay(
    attempt: int,
    *,
    base_seconds: float,
    max_seconds: float,
    jitter_ratio: float,
) -> float:
    """Bounded exponential backoff with jitter.

    ``attempt`` is zero-based (the delay after the first failure is ``base``;
    the next is ``2 * base``, ... capped at ``max_seconds``). The result is
    uniform in ``[raw * (1 - jitter), raw]`` so the schedule is never longer
    than the exponential cap but arrivals are spread out.
    """
    raw = min(max_seconds, base_seconds * (2 ** max(0, attempt)))
    raw = max(0.0, raw)
    jitter = min(1.0, max(0.0, jitter_ratio))
    if jitter <= 0.0 or raw == 0.0:
        return raw
    return raw * random.uniform(1.0 - jitter, 1.0)


def _is_retryable_status(status: int | None) -> bool:
    if status is None:
        return True
    return status in _RETRYABLE_STATUS_CODES or status >= 500


def _redacted_url(url: str) -> str:
    """Keep destination origin only; webhook paths/queries can hold secrets."""
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urllib.parse.urlunsplit((parsed.scheme, host, "", "", ""))
    except Exception:
        return ""


@dataclass
class _AttemptResult:
    ok: bool
    status: int | None
    error: str | None
    retryable: bool


def record_dead_letter(
    *,
    delivery_id: str,
    event_type: str,
    event: dict[str, Any],
    payload: dict[str, Any],
    attempts: int,
    last_status_code: int | None,
    last_error: str | None,
    webhook_url: str,
) -> None:
    """Best-effort DLQ persistence. Never raises; a lost row degrades to a log."""
    try:
        from app.modules.webhooks.webhook_dead_letter_service import (
            webhook_dead_letter_service,
        )

        webhook_dead_letter_service.record(
            delivery_id=delivery_id,
            event_type=event_type,
            event=event,
            payload=payload,
            attempts=attempts,
            last_status_code=last_status_code,
            last_error=last_error,
            webhook_url=_redacted_url(webhook_url),
        )
    except Exception:
        logger.warning(
            "event webhook %s dead-letter persistence failed (ignored)",
            event_type,
            exc_info=True,
        )


class WebhookEventSink:
    """OSS default: POST signed events with retries and a dead-letter fallback."""

    def __init__(
        self,
        urls: dict[str, str] | None = None,
        *,
        secret: str | None = None,
        max_attempts: int | None = None,
        backoff_base_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        jitter_ratio: float | None = None,
        timeout_seconds: float | None = None,
        sleep=None,
        dead_letter_writer=None,
    ) -> None:
        self._urls = urls if urls is not None else _urls_from_config()
        self._secret = secret
        self._max_attempts = max_attempts
        self._backoff_base_seconds = backoff_base_seconds
        self._backoff_max_seconds = backoff_max_seconds
        self._jitter_ratio = jitter_ratio
        self._timeout_seconds = timeout_seconds
        self._sleep = sleep
        self._dead_letter_writer = dead_letter_writer

    def _config_value(self, override, attr: str, default):
        if override is not None:
            return override
        return getattr(config, attr, default)

    def _delay(self, attempt: int) -> float:
        return compute_retry_delay(
            attempt,
            base_seconds=float(
                self._config_value(
                    self._backoff_base_seconds,
                    "EVENTS_WEBHOOK_BACKOFF_BASE_SECONDS",
                    1.0,
                )
            ),
            max_seconds=float(
                self._config_value(
                    self._backoff_max_seconds,
                    "EVENTS_WEBHOOK_BACKOFF_MAX_SECONDS",
                    60.0,
                )
            ),
            jitter_ratio=float(
                self._config_value(
                    self._jitter_ratio, "EVENTS_WEBHOOK_JITTER_RATIO", 0.5
                )
            ),
        )

    def _post_once(
        self, url: str, body: bytes, headers: dict[str, str], timeout: float
    ) -> _AttemptResult:
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec - operator-configured URL
                status = int(getattr(resp, "status", getattr(resp, "code", 200)) or 200)
                if status >= 400:
                    return _AttemptResult(
                        ok=False,
                        status=status,
                        error=f"http {status}",
                        retryable=_is_retryable_status(status),
                    )
                return _AttemptResult(
                    ok=True, status=status, error=None, retryable=False
                )
        except urllib.error.HTTPError as exc:
            status = int(exc.code or 0) or None
            return _AttemptResult(
                ok=False,
                status=status,
                error=f"http {status}",
                retryable=_is_retryable_status(status),
            )
        except Exception as exc:  # URLError, timeout, DNS, TLS, connection reset
            return _AttemptResult(
                ok=False,
                status=None,
                error=f"{type(exc).__name__}: {exc}",
                retryable=True,
            )

    def emit(self, event: dict[str, Any]) -> None:
        if not events_enabled():
            logger.debug("event: webhooks disabled (dropped)")
            return
        if not isinstance(event, dict):
            return
        safe_event = _sanitize(event)
        event_type = str(safe_event.get("type", ""))
        url = self._urls.get(event_type)
        if not url:
            logger.debug("event: no webhook for %s (dropped)", event_type)
            return

        body = json.dumps(safe_event, default=str).encode("utf-8")
        delivery_id = str(uuid.uuid4())
        timestamp = str(int(time.time()))
        secret = self._config_value(self._secret, "EVENTS_WEBHOOK_SECRET", "")
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "User-Agent": f"echo-gate/{config.VERSION}",
            DELIVERY_ID_HEADER: delivery_id,
            # Alias for consumers that read the shorter header name.
            DELIVERY_HEADER: delivery_id,
            TIMESTAMP_HEADER: timestamp,
        }
        if secret:
            headers[SIGNATURE_HEADER] = compute_signature(str(secret), body)
        timeout = float(
            self._config_value(
                self._timeout_seconds, "EVENTS_WEBHOOK_TIMEOUT_SECONDS", 5.0
            )
        )
        try:
            max_attempts = max(
                1,
                int(
                    self._config_value(
                        self._max_attempts, "EVENTS_WEBHOOK_MAX_ATTEMPTS", 4
                    )
                ),
            )
        except (TypeError, ValueError):
            max_attempts = 4

        attempt = 0
        last_status: int | None = None
        last_error: str | None = None
        while attempt < max_attempts:
            attempt += 1
            result = self._post_once(url, body, headers, max(0.1, timeout))
            if result.ok:
                return
            last_status = result.status
            last_error = result.error
            if not result.retryable:
                logger.warning(
                    "event webhook %s attempt %s/%s rejected (%s); dead-lettering",
                    event_type,
                    attempt,
                    max_attempts,
                    result.error,
                )
                break
            if attempt < max_attempts:
                delay = self._delay(attempt - 1)
                logger.warning(
                    "event webhook %s attempt %s/%s failed (%s); retrying in %.2fs",
                    event_type,
                    attempt,
                    max_attempts,
                    result.error,
                    delay,
                )
                try:
                    (self._sleep or time.sleep)(delay)
                except Exception:  # pragma: no cover - sleep should not break delivery
                    logger.debug("event webhook retry sleep interrupted", exc_info=True)
        else:
            logger.warning(
                "event webhook %s exhausted %s attempts (%s); dead-lettering",
                event_type,
                attempt,
                last_error,
            )

        writer = self._dead_letter_writer or record_dead_letter
        payload = safe_event.get("payload")
        if not isinstance(payload, dict):
            payload = {"value": payload}
        try:
            writer(
                delivery_id=delivery_id,
                event_type=event_type,
                event=safe_event,
                payload=payload,
                attempts=attempt,
                last_status_code=last_status,
                last_error=last_error,
                webhook_url=url,
            )
        except Exception:  # pragma: no cover - fail-open by design
            logger.warning(
                "event webhook %s dead-letter writer failed (ignored)",
                event_type,
                exc_info=True,
            )


def _webhook_url(event_type: str) -> str:
    name = _WEBHOOK_CONFIG.get(event_type)
    if not name:
        return ""
    return (getattr(config, name, "") or "").strip()


def _urls_from_config() -> dict[str, str]:
    return {event_type: _webhook_url(event_type) for event_type in _KNOWN_EVENTS}


_sink: EventSink | None = None


def events_enabled() -> bool:
    """Whether this deployment may emit events at all (kill switch)."""
    return bool(getattr(config, "EVENTS_ENABLED", True))


def is_configured(event_type: str) -> bool:
    """Whether ``event_type`` has a destination, i.e. is worth building at all.

    Checked before dispatch so the OSS default (no webhook URLs) adds nothing
    to any request path.
    """
    if not events_enabled():
        return False
    if _sink is not None:
        # An injected sink (cloud overlay) decides for itself; it may fan out
        # to destinations that are not in config.
        return True
    return bool(_webhook_url(event_type))


def default_sink() -> EventSink:
    return _sink or WebhookEventSink()


def set_event_sink(sink: EventSink | None) -> None:
    """Cloud overlay injection point (mirrors metering.default_sink swap)."""
    global _sink
    _sink = sink


def _sanitize(value: Any) -> Any:
    """Recursively drop credential-shaped keys from an event payload."""
    if isinstance(value, dict):
        return {
            key: _sanitize(item)
            for key, item in value.items()
            if str(key).strip().lower() not in _SENSITIVE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    return value


def _build_event(
    event_type: str, payload: dict[str, Any] | None
) -> dict[str, Any] | None:
    if event_type not in _KNOWN_EVENTS:
        logger.debug("event: unknown type %s (dropped)", event_type)
        return None
    return {
        "type": event_type,
        "ts": time.time(),
        "payload": _sanitize(payload or {}),
    }


def deliver(event: dict[str, Any]) -> None:
    """Deliver one event to the sink. Never raises."""
    try:
        default_sink().emit(event)
    except Exception:  # pragma: no cover - fail-open by design
        logger.warning("event sink failed (ignored)", exc_info=True)


def _celery_delivery_task():
    """Resolve the Celery delivery task, or ``None`` when Celery is unavailable.

    The task lives in ``app.core.tasks`` (where Celery tasks belong) and is
    imported lazily: importing ``app.worker.celery_app`` at module scope would
    create an import cycle with this module, which previously made task
    registration depend on import order.
    """
    try:
        from app.core.tasks import deliver_event

        return deliver_event
    except Exception:  # pragma: no cover - celery not installed/configured
        logger.debug("event celery task unavailable; using in-process delivery")
        return None


def _dispatch(event: dict[str, Any]) -> None:
    """Hand delivery to Celery, else to a task/thread. Never blocks the caller."""
    try:
        from app.core.helpers import is_celery_broker_online

        if is_celery_broker_online():
            task = _celery_delivery_task()
            if task is not None:
                try:
                    task.delay(event)
                    return
                except Exception:
                    logger.warning(
                        "event celery dispatch failed (ignored)", exc_info=True
                    )
    except Exception:  # pragma: no cover - broker probe unavailable
        logger.debug("event broker probe failed; using in-process delivery")

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # Sync caller with no event loop: use a daemon thread so a slow or
        # hanging webhook cannot delay the caller.
        threading.Thread(
            target=deliver, args=(event,), name="event-delivery", daemon=True
        ).start()
        return

    loop.create_task(asyncio.to_thread(deliver, event))


def emit_event(
    event_type: str,
    payload: dict[str, Any] | None = None,
    sink: EventSink | None = None,
) -> dict[str, Any] | None:
    """Build + dispatch one typed event. Fail-open; never raises.

    Returns the dispatched event, or ``None`` when the type is unknown or the
    deployment has not configured a destination for it.
    """
    event = _build_event(event_type, payload)
    if event is None:
        return None

    if sink is not None:
        try:
            sink.emit(event)
        except Exception:  # pragma: no cover - fail-open by design
            logger.warning("event sink failed (ignored)", exc_info=True)
        return event

    if not is_configured(event_type):
        logger.debug("event: %s has no destination (dropped)", event_type)
        return None

    try:
        _dispatch(event)
    except Exception:  # pragma: no cover - fail-open by design
        logger.warning("event dispatch failed (ignored)", exc_info=True)
    return event


# --- Typed emitters -------------------------------------------------------
#
# Thin, documented wrappers so call sites read as intent. Every one is safe to
# call from a background task: they never raise and never perform webhook I/O
# inline.


def emit_cache_miss(
    *,
    exact_hash: str | None = None,
    tenant_id: str | None = None,
    user_id: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    intent: str | None = None,
    source: str = "provider",
    cache_mode: str | None = None,
    latency_ms: int | None = None,
) -> dict[str, Any] | None:
    """A request missed the cache and was served by a provider."""
    return emit_event(
        EVENT_CACHE_MISS,
        {
            "exact_hash": exact_hash,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "provider": provider,
            "model": model,
            "intent": intent,
            "source": source,
            "cache_mode": cache_mode,
            "latency_ms": latency_ms,
        },
    )


def emit_quota_exceeded(
    *,
    reason: str,
    tenant_id: str | None = None,
    user_id: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    limit: int | None = None,
    used: int | None = None,
    retry_after_seconds: int | None = None,
) -> dict[str, Any] | None:
    """A caller was refused by a quota/rate/budget limit.

    ``reason`` is one of ``rate_limit``, ``token_limit``, ``budget_exhausted``.
    ``user_id`` is the identity resolved from the API key, never the
    caller-supplied ``user`` body field.
    """
    return emit_event(
        EVENT_QUOTA_EXCEEDED,
        {
            "reason": reason,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "provider": provider,
            "model": model,
            "limit": limit,
            "used": used,
            "retry_after_seconds": retry_after_seconds,
        },
    )


def emit_provider_failure(
    *,
    provider: str,
    model: str | None = None,
    error_code: str | None = None,
    status_code: int | None = None,
    detail: str | None = None,
    tenant_id: str | None = None,
    final: bool = False,
) -> dict[str, Any] | None:
    """One upstream provider attempt failed.

    ``final`` marks the last candidate, i.e. the failure that the caller sees.
    ``detail`` is the provider's short error text; it never contains the prompt.
    """
    return emit_event(
        EVENT_PROVIDER_FAILURE,
        {
            "provider": provider,
            "model": model,
            "error_code": error_code,
            "status_code": status_code,
            "detail": detail,
            "tenant_id": tenant_id,
            "final": final,
        },
    )


def emit_audit_failed(
    *,
    exact_hash: str | None,
    tenant_id: str | None = None,
    model: str | None = None,
    match_type: str | None = None,
    rerank_score: float | None = None,
    vector_similarity: float | None = None,
    evicted: bool = False,
    reason: str = "non_equivalent",
) -> dict[str, Any] | None:
    """A sampled cache audit did not validate its entry.

    ``reason`` is ``non_equivalent`` (the cached answer disagreed with a fresh
    one), ``fresh_completion_failed`` (no ground truth could be fetched), or
    ``audit_error`` (the audit itself raised).
    """
    return emit_event(
        EVENT_AUDIT_FAILED,
        {
            "exact_hash": exact_hash,
            "tenant_id": tenant_id,
            "model": model,
            "match_type": match_type,
            "rerank_score": rerank_score,
            "vector_similarity": vector_similarity,
            "evicted": evicted,
            "reason": reason,
        },
    )


def _emit_byok(
    event_type: str,
    *,
    credential_id: int,
    tenant_id: str,
    provider: str,
    label: str,
    key_suffix: str,
    **extra: Any,
) -> dict[str, Any] | None:
    """Emit BYOK lifecycle metadata. Never pass secret material here."""
    return emit_event(
        event_type,
        {
            "credential_id": credential_id,
            "tenant_id": tenant_id,
            "provider": provider,
            "label": label,
            "key_suffix": key_suffix,
            **extra,
        },
    )


def emit_byok_credential_created(
    *, credential_id: int, tenant_id: str, provider: str, label: str, key_suffix: str
) -> dict[str, Any] | None:
    """A tenant stored a new provider credential."""
    return _emit_byok(
        EVENT_BYOK_CREDENTIAL_CREATED,
        credential_id=credential_id,
        tenant_id=tenant_id,
        provider=provider,
        label=label,
        key_suffix=key_suffix,
    )


def emit_byok_credential_revoked(
    *, credential_id: int, tenant_id: str, provider: str, label: str, key_suffix: str
) -> dict[str, Any] | None:
    """A tenant revoked a provider credential."""
    return _emit_byok(
        EVENT_BYOK_CREDENTIAL_REVOKED,
        credential_id=credential_id,
        tenant_id=tenant_id,
        provider=provider,
        label=label,
        key_suffix=key_suffix,
    )


def emit_byok_credential_used(
    *,
    credential_id: int,
    tenant_id: str,
    provider: str,
    label: str,
    key_suffix: str,
    model: str | None = None,
) -> dict[str, Any] | None:
    """A provider call used a tenant credential (throttled by the router)."""
    return _emit_byok(
        EVENT_BYOK_CREDENTIAL_USED,
        credential_id=credential_id,
        tenant_id=tenant_id,
        provider=provider,
        label=label,
        key_suffix=key_suffix,
        model=model,
    )

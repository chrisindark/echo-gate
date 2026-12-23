"""Caller-facing routing diagnostics.

Records why an ``auto``/alias request was served by a particular provider/model
or why it failed: which candidates were tried, which were skipped (circuit open,
bulkhead), and which upstream errors occurred. Only caller-relevant facts are
included; provider fleet capacity, breaker timers, and internal concurrency are
deliberately excluded.

Serialized as compact ASCII JSON in ``X-EchoGate-Route-Attempts`` (bounded to
8 attempts) so it works for buffered and streamed responses without changing
the OpenAI-compatible body schema.
"""

from __future__ import annotations

import json
from typing import Any

from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.constants import EchoGateHeaders

MAX_ROUTING_ATTEMPTS = 8
_MAX_TEXT_LEN = 120


def _clip(value: Any, limit: int = _MAX_TEXT_LEN) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def make_attempt(
    *,
    service: str,
    model: str,
    outcome: str,
    reason: str,
    status_code: int | None = None,
    upstream_retry_after_seconds: int | None = None,
    upstream_limit_observed: bool = False,
) -> dict[str, Any]:
    attempt: dict[str, Any] = {
        "service": _clip(service),
        "model": _clip(model),
        "outcome": outcome,
        "reason": _clip(reason, 60),
    }
    if status_code is not None:
        attempt["status_code"] = int(status_code)
    if upstream_retry_after_seconds is not None:
        attempt["upstream_retry_after_seconds"] = max(
            0, int(upstream_retry_after_seconds)
        )
    if upstream_limit_observed:
        attempt["upstream_limit_observed"] = True
    return attempt


def build_routing_diagnostics(
    *,
    requested_provider: str | None,
    requested_model: str | None,
    attempts: list[dict[str, Any]],
) -> dict[str, Any]:
    bounded = attempts[:MAX_ROUTING_ATTEMPTS]
    return {
        "requested_provider": _clip(requested_provider) if requested_provider else None,
        "requested_model": _clip(requested_model) if requested_model else None,
        "attempts": bounded,
        "truncated": len(attempts) > MAX_ROUTING_ATTEMPTS,
    }


def serialize_routing_diagnostics(diagnostics: dict[str, Any]) -> str:
    return json.dumps(diagnostics, separators=(",", ":"), ensure_ascii=True)


def attach_routing_diagnostics(exc: BaseException, diagnostics: dict[str, Any]) -> None:
    """Attach diagnostics to an exception so the error envelope emits the header."""
    exc._routing_diagnostics = diagnostics
    if isinstance(exc, StarletteHTTPException):
        headers = dict(exc.headers or {})
        headers[EchoGateHeaders.ROUTE_ATTEMPTS] = serialize_routing_diagnostics(
            diagnostics
        )
        exc.headers = headers


def get_routing_diagnostics(exc: BaseException) -> dict[str, Any] | None:
    value = getattr(exc, "_routing_diagnostics", None)
    return value if isinstance(value, dict) else None

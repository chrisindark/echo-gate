"""Fail-open audit middleware for privileged (admin-guarded) actions.

Pure ASGI middleware: it wraps the application without buffering request or
response bodies (streaming endpoints pass through untouched), and after the
response completes it writes exactly one ``admin_audit_log`` row when:

* the request presented a valid admin key (``AdminApiKeyGuard`` stamps
  ``admin_key_id`` onto the scope/state — every admin-guarded route,
  including future ones, is covered by construction), and
* the method is not safe (non-GET/HEAD/OPTIONS), and
* the response status is 2xx (only actions that actually happened are
  audited; rejected/failed attempts mutate nothing).

Non-admin requests — including tenant-key chat completions — never touch
the audit path. A failed audit write is logged at WARNING and swallowed:
Phase 7 requires that audit code introduce no new 5xx paths, so a lost row
degrades to a log line, never to a failed privileged request.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from app.modules.admin.admin_audit_log_service import admin_audit_log_service

logger = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


def should_audit(
    method: str, status: int | None, actor_admin_key_id: int | None
) -> bool:
    """Pure decision: is this exchange a successful privileged action?"""
    return (
        actor_admin_key_id is not None
        and method.upper() not in SAFE_METHODS
        and status is not None
        and 200 <= status < 300
    )


def actor_admin_key_id(scope: Scope) -> int | None:
    """Actor id stamped by AdminApiKeyGuard, if the guard ran and passed."""
    value = scope.get("admin_key_id")
    if value is None:
        state = scope.get("state") or {}
        value = state.get("admin_key_id")
    return value if isinstance(value, int) else None


def request_id(scope: Scope) -> str | None:
    """Correlation id set by CorrelationIdMiddleware, else the client header."""
    correlation_id = scope.get("correlation_id")
    if correlation_id:
        return str(correlation_id)
    for name, value in scope.get("headers") or []:
        if name.lower() == b"x-correlation-id":
            return value.decode("latin-1")
    return None


class AdminAuditMiddleware:
    """Write one audit row per successful privileged mutating request."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        status: int | None = None

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message.get("type") == "http.response.start":
                status = message.get("status")
            await send(message)

        await self.app(scope, receive, send_wrapper)

        actor_id = actor_admin_key_id(scope)
        method = str(scope.get("method", ""))
        if not should_audit(method, status, actor_id):
            return

        route = scope.get("route")
        template = getattr(route, "path", None) or scope.get("path", "")
        try:
            await asyncio.to_thread(
                admin_audit_log_service.record,
                actor_admin_key_id=actor_id,
                action=f"{method.upper()} {template}",
                target=str(scope.get("path", "")),
                request_id=request_id(scope),
            )
        except Exception:
            logger.warning(
                "admin audit write failed (fail-open, action not recorded)",
                exc_info=True,
            )

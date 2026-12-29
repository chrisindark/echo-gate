import asyncio
import logging
import math
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders

from app.core.constants import EchoGateHeaders, ErrorCode
from app.core.error_envelopes import build_gateway_error_response
from app.core.identity import (
    API_KEY_HEADER,
    AUTHORIZATION_HEADER,
    ORGANIZATION_HEADER,
    api_key_from_headers,
)
from app.core.logger import correlation_id_ctx_var
from app.core.metrics import observe_http_request
from app.core.rls import ANONYMOUS_TENANT, rls_context
from app.core.telemetry import correlation_trace_id, trace_context_from_id, trace_span

logger = logging.getLogger(__name__)

_DOCS_PATHS = ("/docs", "/redoc", "/coverage")
_API_CSP = (
    "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "worker-src 'self' blob:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)

_MAX_RATE_LIMIT_BUCKETS = 10_000
_RATE_LIMIT_EXEMPT_PATHS = frozenset({"/", "/metrics", "/openapi.json"})
SAFE_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def get_client_ip(scope, headers: Headers) -> str:
    """Resolve the caller address from the proxy hop, then the socket peer."""
    forwarded_for = headers.get("x-forwarded-for")
    if forwarded_for:
        first = forwarded_for.split(",")[0].strip()
        if first:
            return first
    client = scope.get("client")
    if client:
        return client[0]
    return "unknown"


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding defensive HTTP response headers."""

    def __init__(self, app, enabled: bool = True) -> None:
        self.app = app
        self.enabled = enabled

    async def __call__(self, scope, receive, send) -> None:
        if not self.enabled or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        is_docs = any(
            path == prefix or path.startswith(f"{prefix}/") for prefix in _DOCS_PATHS
        )
        csp = _DOCS_CSP if is_docs else _API_CSP

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                defaults = {
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Referrer-Policy": "strict-origin-when-cross-origin",
                    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                    "X-DNS-Prefetch-Control": "off",
                    "Strict-Transport-Security": "max-age=31536000",
                    "Content-Security-Policy": csp,
                }
                for name, value in defaults.items():
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_wrapper)


class RequestRateLimitMiddleware:
    """Bounded in-memory fixed-window rate limiter keyed by client IP.

    Best-effort per instance: multi-instance/serverless deployments should pair
    this with an edge/WAF limiter for a global ceiling.
    """

    def __init__(
        self,
        app,
        *,
        enabled: bool = True,
        max_requests: int = 600,
        window_seconds: int = 60,
    ) -> None:
        self.app = app
        self.enabled = enabled
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1, window_seconds)
        self._buckets: dict[str, tuple[int, float]] = {}
        self._overflow: tuple[int, float] | None = None

    @staticmethod
    def _is_exempt(path: str, method: str) -> bool:
        if method == "OPTIONS":
            return True
        if path in _RATE_LIMIT_EXEMPT_PATHS:
            return True
        return (
            path.startswith("/api/v1/health")
            or path.startswith("/health")
            or path.startswith(_DOCS_PATHS)
            or path.startswith("/docs/")
        )

    def _acquire(self, key: str, now: float) -> tuple[int, float]:
        bucket = self._buckets.get(key)
        if bucket is not None and bucket[1] <= now:
            bucket = None
        if bucket is None:
            if len(self._buckets) >= _MAX_RATE_LIMIT_BUCKETS:
                self._evict_expired(now)
            if len(self._buckets) < _MAX_RATE_LIMIT_BUCKETS:
                bucket = (0, now + self.window_seconds)
                self._buckets[key] = bucket
            else:
                if self._overflow is None or self._overflow[1] <= now:
                    self._overflow = (0, now + self.window_seconds)
                bucket = self._overflow
        count, expires_at = bucket
        count += 1
        updated = (count, expires_at)
        if bucket is self._overflow or key not in self._buckets:
            self._overflow = updated
        else:
            self._buckets[key] = updated
        return updated

    def _evict_expired(self, now: float) -> None:
        expired = [key for key, (_, exp) in self._buckets.items() if exp <= now]
        for key in expired:
            self._buckets.pop(key, None)

    async def __call__(self, scope, receive, send) -> None:
        if not self.enabled or scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        method = scope.get("method", "GET")
        if self._is_exempt(path, method):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        now = time.monotonic()
        count, expires_at = self._acquire(get_client_ip(scope, headers), now)
        reset_seconds = max(1, math.ceil(expires_at - now))
        remaining = max(0, self.max_requests - count)
        limiter_headers = {
            EchoGateHeaders.RATE_LIMIT_LIMIT: str(self.max_requests),
            EchoGateHeaders.RATE_LIMIT_REMAINING: str(remaining),
            EchoGateHeaders.RATE_LIMIT_RESET: str(reset_seconds),
        }
        if count > self.max_requests:
            limiter_headers[EchoGateHeaders.RETRY_AFTER] = str(reset_seconds)
            response = build_gateway_error_response(
                path,
                429,
                "Rate limit exceeded. Retry later.",
                code=ErrorCode.REQUEST_RATE_LIMITED,
                headers=limiter_headers,
            )
            await response(scope, receive, send)
            return

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                resp_headers = MutableHeaders(scope=message)
                for name, value in limiter_headers.items():
                    resp_headers[name] = value
            await send(message)

        await self.app(scope, receive, send_wrapper)


class RequestBodyLimitMiddleware:
    """Reject requests whose body exceeds ``max_body_bytes`` with HTTP 413."""

    def __init__(self, app, *, max_body_bytes: int = 4 * 1024 * 1024) -> None:
        self.app = app
        self.max_body_bytes = max(0, max_body_bytes)

    async def __call__(self, scope, receive, send) -> None:
        if self.max_body_bytes <= 0 or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                parsed_cl = int(content_length)
            except ValueError:
                parsed_cl = -1
            if parsed_cl < 0:
                response = build_gateway_error_response(
                    path,
                    400,
                    "Invalid Content-Length header.",
                    code=ErrorCode.VALIDATION_ERROR,
                )
                await response(scope, receive, send)
                return
            if parsed_cl > self.max_body_bytes:
                await self._reject(scope, receive, send, path)
                return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                if message["type"] == "http.disconnect":
                    return
                continue
            body = message.get("body", b"")
            total += len(body)
            if total > self.max_body_bytes:
                await self._reject(scope, receive, send, path)
                return
            if body:
                chunks.append(body)
            if not message.get("more_body", False):
                break

        body_bytes = b"".join(chunks)
        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {
                    "type": "http.request",
                    "body": body_bytes,
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, replay_receive, send)

    async def _reject(self, scope, receive, send, path: str) -> None:
        response = build_gateway_error_response(
            path,
            413,
            f"Request body exceeds the {self.max_body_bytes} byte limit.",
            code=ErrorCode.REQUEST_BODY_TOO_LARGE,
        )
        await response(scope, receive, send)


def resolve_safe_header_id(headers: Headers, name: str) -> str | None:
    """Return a validated incoming request/correlation id, or None.

    Rejecting unsafe values keeps attacker-controlled header contents out of
    log lines, response headers, trace ids, and fixed-width DB columns.
    """
    raw = headers.get(name)
    if not raw:
        return None
    candidate = raw.strip()
    if not SAFE_CORRELATION_ID_RE.fullmatch(candidate):
        return None
    return candidate


class CorrelationIdMiddleware:
    """
    Pure ASGI middleware that:
    1. Reads or generates request ID and correlation ID from incoming HTTP headers.
    2. Sets correlation_id_ctx_var for the lifecycle of the request (including streaming).
    3. Appends X-Correlation-ID and X-Request-ID headers to the response.
    4. Logs structured access information with HTTP status and latency.

    Implemented as pure ASGI (rather than ``BaseHTTPMiddleware``) so
    ``StreamingResponse`` chunks flow directly without Starlette's task-group
    stream wrapping or buffering.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        request_id = resolve_safe_header_id(headers, "x-request-id") or str(
            uuid.uuid4()
        )
        correlation_id = (
            resolve_safe_header_id(headers, "x-correlation-id") or request_id
        )
        trace_id = correlation_trace_id(correlation_id)
        scope["correlation_id"] = correlation_id

        if trace_id is not None:
            scope["trace_id"] = trace_id
            scope["otel_trace_id"] = format(trace_id, "032x")

        token = correlation_id_ctx_var.set(correlation_id)

        start_time = time.perf_counter()
        status_code = 500
        method = scope.get("method", "GET")
        # Uptime monitors probe with HEAD, but FastAPI/Starlette GET routes do
        # not auto-match it (405). Route HEAD as GET on an inner scope, keep the
        # original method for logs/metrics, and strip response body chunks
        # while preserving status/headers (including Content-Length).
        is_head = method == "HEAD"
        inner_scope = dict(scope) if is_head else scope
        if is_head:
            inner_scope["method"] = "GET"
            inner_scope["original_method"] = "HEAD"
        raw_path = scope.get("path", "/")

        span_attrs = {
            "http.method": method,
            "http.route": raw_path,
            "correlation_id": correlation_id,
        }

        async def send_wrapper(message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                resp_headers = MutableHeaders(scope=message)
                resp_headers[EchoGateHeaders.CORRELATION_ID] = correlation_id
                resp_headers[EchoGateHeaders.REQUEST_ID] = request_id
            if is_head and message["type"] == "http.response.body":
                if message.get("more_body", False):
                    return
                message = {**message, "body": b"", "more_body": False}
            await send(message)

        with (
            trace_context_from_id(trace_id),
            trace_span("http.server.request", span_attrs),
        ):
            try:
                await self.app(inner_scope, receive, send_wrapper)
            finally:
                end_time = time.perf_counter()
                process_time = end_time - start_time
                duration_ms = round(process_time * 1000, 2)

                client_ip = get_client_ip(scope, headers)

                http_version = scope.get("http_version", "1.1")

                logger.info(
                    f'{client_ip} - "{method} {raw_path} HTTP/{http_version}" {status_code} '
                    f"({process_time:.3f}s) [req_id={request_id}]",
                    extra={
                        "http_method": method,
                        "http_path": raw_path,
                        "http_status": status_code,
                        "duration_ms": duration_ms,
                        "client_ip": client_ip,
                        "http_version": http_version,
                        "request_id": request_id,
                    },
                )
                # Bounded route-template label: never emit raw ids or the
                # scrape endpoint itself.
                route = inner_scope.get("route")
                route_path = getattr(route, "path", None) if route is not None else None
                if not route_path:
                    route_path = (
                        raw_path
                        if raw_path in ("/", "/metrics")
                        or raw_path.startswith("/api/v1/health")
                        else "unmatched"
                    )
                if route_path != "/metrics":
                    observe_http_request(
                        method=method,
                        path=route_path,
                        status_code=status_code,
                        duration_seconds=process_time,
                    )
                correlation_id_ctx_var.reset(token)


class UserMiddleware:
    """Publish the resolved caller identity as ``request.state.user``.

    ``TenantContextMiddleware`` runs first and is the only source of identity:
    an ``X-API-Key`` or ``Authorization: Bearer`` credential resolved
    server-side to a tenant/user, else ``anonymous``.

    Implemented as pure ASGI (rather than ``BaseHTTPMiddleware``) so
    ``StreamingResponse`` passes through directly without stream buffering.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        state["user"] = state.get("user_id") or ANONYMOUS_TENANT
        await self.app(scope, receive, send)


class TenantContextMiddleware:
    """Establish the Postgres RLS tenant context for each request.

    Written as a pure ASGI middleware (not ``BaseHTTPMiddleware``) so the
    contextvars set here are visible to the endpoint and its thread-pool work,
    which is what the RLS GUC hook in ``app.core.rls`` reads.

    Resolution order:
    1. ``X-API-Key`` resolved server-side to a tenant/user (trusted).
    2. ``Authorization: Bearer <key>`` resolved the same way, for OpenAI SDK
       compatibility. An explicit ``X-API-Key`` wins if both are present.
    3. ``anonymous`` tenant.

    ``X-Tenant-ID``/``X-User-ID`` are deliberately **not** read here. They are
    caller-supplied, so honouring them meant anyone who could reach the gateway
    could pick the tenant its request ran as — and, combined with the request
    body, read another tenant's cache. Only the two server-resolved credential
    headers establish identity.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        api_key = api_key_from_headers(headers)
        tenant_id: str | None = None
        user_id: str | None = None
        resolved_identity = None

        if api_key:
            # IdentityProvider seam (OSS: ApiKeyIdentityProvider). A cloud
            # overlay registers OidcIdentityProvider here; the resolution
            # order and trust model are unchanged. Pass the original headers
            # through so a cloud provider can read a bearer JWT itself.
            from app.core.identity import default_provider

            provider = default_provider()

            def _resolve() -> None:
                nonlocal tenant_id, user_id, resolved_identity
                provider_headers = {
                    API_KEY_HEADER: headers.get(API_KEY_HEADER) or "",
                    AUTHORIZATION_HEADER: headers.get(AUTHORIZATION_HEADER) or "",
                }
                org_header = headers.get(ORGANIZATION_HEADER)
                if org_header is not None:
                    provider_headers[ORGANIZATION_HEADER] = org_header
                resolved_identity = provider.resolve(provider_headers)
                if resolved_identity is not None:
                    tenant_id = resolved_identity.tenant_id
                    user_id = resolved_identity.user_id

            await asyncio.to_thread(_resolve)

        state = scope.setdefault("state", {})
        state["tenant_id"] = tenant_id or ANONYMOUS_TENANT
        state["user_id"] = user_id
        # The route guard reuses this result instead of resolving the same
        # credential a second time. ``None`` means a key was presented but
        # could not be resolved, which the guard must reject with a 401.
        state["api_key"] = api_key
        state["resolved_identity"] = resolved_identity
        state["org_id"] = getattr(resolved_identity, "org_id", None)
        state["org_scopes"] = getattr(resolved_identity, "org_scopes", None)

        with rls_context(tenant_id=tenant_id, user_id=user_id):
            await self.app(scope, receive, send)

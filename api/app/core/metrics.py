"""Prometheus metrics for the gateway (Phase 7.1).

Exposes a scrapeable ``/metrics`` endpoint plus small fail-open recording
helpers used by the request middleware, cache path, quota guard, circuit
breaker, and data-plane services.

Design rules:

* **Fail-open everywhere.** Prometheus is optional observability: an import,
  registry, or scrape failure is logged and the gateway keeps serving. Metric
  helpers swallow their own errors so an instrumentation bug can never become a
  5xx on the request path.
* **Bounded labels.** Only normalized route templates, provider names, cache
  layers, quota reasons, error classes, and queue names are labelled — never
  keys, prompts, tenant ids, or raw paths with ids.
* **Low-cardinality names.** Every metric is prefixed ``echogate_`` and follows
  Prometheus naming conventions (``_total`` counters, ``_seconds`` histograms).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterable
from typing import Any

from app.core.config import config

logger = logging.getLogger(__name__)

_PROMETHEUS_AVAILABLE = False
_METRICS_READY = False
_INITIALIZED = False
_INIT_ERROR: str | None = None

_REGISTRY: Any = None
_GENERATE_LATEST: Any = None
_CONTENT_TYPE: str = "text/plain; version=0.0.4; charset=utf-8"

HTTP_REQUESTS_TOTAL: Any = None
HTTP_REQUEST_DURATION_SECONDS: Any = None
HTTP_ERRORS_TOTAL: Any = None
CACHE_REQUESTS_TOTAL: Any = None
CACHE_HIT_RATE: Any = None
CACHE_TIME_SAVED_SECONDS_TOTAL: Any = None
CACHE_COST_SAVED_USD_TOTAL: Any = None
QUOTA_REJECTIONS_TOTAL: Any = None
PROVIDER_ERRORS_TOTAL: Any = None
CIRCUIT_BREAKER_STATE: Any = None
QUEUE_DEPTH: Any = None

_HTTP_DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
)

_LOCK = threading.Lock()
_cache_counts: dict[str, list[int]] = {}
_breaker_states: dict[str, float] = {}
_provider_latency_ewma: float | None = None
_DEFAULT_PROVIDER_LATENCY_SECONDS = 1.0


def _build_metrics() -> None:
    """Create a private registry and all collectors; raises on any failure."""
    global _REGISTRY, _GENERATE_LATEST, _CONTENT_TYPE, _PROMETHEUS_AVAILABLE
    global HTTP_REQUESTS_TOTAL, HTTP_REQUEST_DURATION_SECONDS, HTTP_ERRORS_TOTAL
    global CACHE_REQUESTS_TOTAL, CACHE_HIT_RATE
    global CACHE_TIME_SAVED_SECONDS_TOTAL, CACHE_COST_SAVED_USD_TOTAL
    global QUOTA_REJECTIONS_TOTAL, PROVIDER_ERRORS_TOTAL
    global CIRCUIT_BREAKER_STATE, QUEUE_DEPTH

    from prometheus_client import (
        CONTENT_TYPE_LATEST,
        CollectorRegistry,
        Counter,
        Gauge,
        Histogram,
        generate_latest,
    )

    registry = CollectorRegistry()

    http_requests = Counter(
        "echogate_http_requests_total",
        "HTTP requests processed by the gateway.",
        ("method", "path", "status"),
        registry=registry,
    )
    http_duration = Histogram(
        "echogate_http_request_duration_seconds",
        "HTTP request latency in seconds.",
        ("method", "path"),
        buckets=_HTTP_DURATION_BUCKETS,
        registry=registry,
    )
    http_errors = Counter(
        "echogate_http_errors_total",
        "HTTP error responses (status >= 400).",
        ("method", "path", "status"),
        registry=registry,
    )
    cache_requests = Counter(
        "echogate_cache_requests_total",
        "Serving-path cache lookup outcomes by layer.",
        ("layer", "result"),
        registry=registry,
    )
    cache_hit_rate = Gauge(
        "echogate_cache_hit_rate",
        "Rolling in-process cache hit ratio (0..1) by layer.",
        ("layer",),
        registry=registry,
    )
    cache_time_saved = Counter(
        "echogate_cache_time_saved_seconds_total",
        "Estimated provider latency avoided by cache hits, in seconds.",
        ("layer",),
        registry=registry,
    )
    cache_cost_saved = Counter(
        "echogate_cache_cost_saved_usd_total",
        "Estimated provider cost avoided by cache hits, in USD.",
        ("layer",),
        registry=registry,
    )
    quota_rejections = Counter(
        "echogate_quota_rejections_total",
        "Requests rejected by quota or concurrency limits.",
        ("reason",),
        registry=registry,
    )
    provider_errors = Counter(
        "echogate_provider_errors_total",
        "Upstream provider failures by provider and error type.",
        ("provider", "error_type"),
        registry=registry,
    )
    breaker_state = Gauge(
        "echogate_circuit_breaker_state",
        "Circuit breaker state per provider (0=closed, 1=half_open, 2=open).",
        ("provider",),
        registry=registry,
    )
    queue_depth = Gauge(
        "echogate_queue_depth",
        "Celery broker queue length (messages waiting) by queue.",
        ("queue",),
        registry=registry,
    )

    # Assign globals only after every collector was constructed so a partial
    # failure never leaves the module with half-built metric objects.
    _REGISTRY = registry
    _GENERATE_LATEST = generate_latest
    _CONTENT_TYPE = CONTENT_TYPE_LATEST
    HTTP_REQUESTS_TOTAL = http_requests
    HTTP_REQUEST_DURATION_SECONDS = http_duration
    HTTP_ERRORS_TOTAL = http_errors
    CACHE_REQUESTS_TOTAL = cache_requests
    CACHE_HIT_RATE = cache_hit_rate
    CACHE_TIME_SAVED_SECONDS_TOTAL = cache_time_saved
    CACHE_COST_SAVED_USD_TOTAL = cache_cost_saved
    QUOTA_REJECTIONS_TOTAL = quota_rejections
    PROVIDER_ERRORS_TOTAL = provider_errors
    CIRCUIT_BREAKER_STATE = breaker_state
    QUEUE_DEPTH = queue_depth
    _PROMETHEUS_AVAILABLE = True


def _initialize_defaults() -> None:
    if QUEUE_DEPTH is not None:
        try:
            QUEUE_DEPTH.labels(queue="celery").set(0.0)
        except Exception:  # pragma: no cover - defensive
            logger.debug("Failed to initialize queue depth metric", exc_info=True)


def init_metrics() -> bool:
    """Initialize Prometheus collectors; never raises.

    Called from the app lifespan. Failures are logged and leave the gateway
    fully operational without metrics (``/metrics`` returns a comment-only body).
    """
    global _METRICS_READY, _INITIALIZED, _INIT_ERROR
    if not getattr(config, "METRICS_ENABLED", True):
        logger.info("Prometheus metrics disabled via METRICS_ENABLED=false")
        _INITIALIZED = True
        return False
    try:
        if not _METRICS_READY:
            _build_metrics()
            _METRICS_READY = True
        _initialize_defaults()
        _INITIALIZED = True
        _INIT_ERROR = None
        return True
    except Exception as exc:  # never block startup on observability misconfig
        _INIT_ERROR = str(exc)
        _METRICS_READY = False
        _INITIALIZED = True
        logger.warning("Failed to initialize Prometheus metrics: %s", exc)
        return False


if not _METRICS_READY:
    # Build at import so instrumentation works even in tests/overlays that do
    # not run the ASGI lifespan. init_metrics() can retry and logs loudly.
    try:
        _build_metrics()
        _METRICS_READY = True
    except Exception as exc:
        _INIT_ERROR = str(exc)
        logger.warning("Failed to initialize Prometheus metrics: %s", exc)


def metrics_content_type() -> str:
    return _CONTENT_TYPE


def render_metrics() -> bytes:
    """Render the Prometheus exposition body. Fail-open, never raises."""
    if not _METRICS_READY or _GENERATE_LATEST is None or _REGISTRY is None:
        return b"# echo-gate metrics unavailable\n"
    try:
        return _GENERATE_LATEST(_REGISTRY)
    except Exception:
        logger.warning("Failed to render Prometheus metrics (ignored)", exc_info=True)
        return b"# echo-gate metrics unavailable\n"


# ---------------------------------------------------------------------------
# Recording helpers (all fail-open)
# ---------------------------------------------------------------------------


def observe_http_request(
    *,
    method: str,
    path: str,
    status_code: int,
    duration_seconds: float,
) -> None:
    try:
        if HTTP_REQUESTS_TOTAL is None or HTTP_REQUEST_DURATION_SECONDS is None:
            return
        method_label = (method or "UNKNOWN").upper()
        status_label = str(int(status_code))
        path_label = path or "unmatched"
        duration = max(0.0, float(duration_seconds))
        HTTP_REQUESTS_TOTAL.labels(
            method=method_label, path=path_label, status=status_label
        ).inc()
        HTTP_REQUEST_DURATION_SECONDS.labels(
            method=method_label, path=path_label
        ).observe(duration)
        if int(status_code) >= 400 and HTTP_ERRORS_TOTAL is not None:
            HTTP_ERRORS_TOTAL.labels(
                method=method_label, path=path_label, status=status_label
            ).inc()
    except Exception:  # pragma: no cover - instrumentation must never raise
        logger.debug("Failed to observe HTTP metric", exc_info=True)


def record_cache_lookup(layer: str, *, hit: bool) -> None:
    try:
        layer_label = (layer or "unknown").strip().lower()
        if CACHE_REQUESTS_TOTAL is not None:
            CACHE_REQUESTS_TOTAL.labels(
                layer=layer_label, result="hit" if hit else "miss"
            ).inc()
        with _LOCK:
            counts = _cache_counts.setdefault(layer_label, [0, 0])
            if hit:
                counts[0] += 1
            counts[1] += 1
            ratio = counts[0] / counts[1] if counts[1] else 0.0
        if CACHE_HIT_RATE is not None:
            CACHE_HIT_RATE.labels(layer=layer_label).set(ratio)
    except Exception:  # pragma: no cover
        logger.debug("Failed to record cache lookup metric", exc_info=True)


def record_cache_savings(
    layer: str,
    *,
    time_saved_seconds: float,
    cost_saved_usd: float,
) -> None:
    try:
        layer_label = (layer or "unknown").strip().lower()
        time_saved = max(0.0, float(time_saved_seconds))
        cost_saved = max(0.0, float(cost_saved_usd))
        if CACHE_TIME_SAVED_SECONDS_TOTAL is not None:
            CACHE_TIME_SAVED_SECONDS_TOTAL.labels(layer=layer_label).inc(time_saved)
        if CACHE_COST_SAVED_USD_TOTAL is not None:
            CACHE_COST_SAVED_USD_TOTAL.labels(layer=layer_label).inc(cost_saved)
    except Exception:  # pragma: no cover
        logger.debug("Failed to record cache savings metric", exc_info=True)


def record_quota_rejection(reason: str) -> None:
    try:
        if QUOTA_REJECTIONS_TOTAL is None:
            return
        QUOTA_REJECTIONS_TOTAL.labels(
            reason=(reason or "unknown").strip().lower()
        ).inc()
    except Exception:  # pragma: no cover
        logger.debug("Failed to record quota rejection metric", exc_info=True)


def _provider_label(provider: str | None) -> str:
    """Base provider name only (never include a BYOK credential suffix)."""
    base = (provider or "unknown").split("#", 1)[0].strip().lower()
    return base or "unknown"


def record_provider_error(provider: str, error_type: str) -> None:
    try:
        if PROVIDER_ERRORS_TOTAL is None:
            return
        PROVIDER_ERRORS_TOTAL.labels(
            provider=_provider_label(provider),
            error_type=(error_type or "unknown")[:64],
        ).inc()
    except Exception:  # pragma: no cover
        logger.debug("Failed to record provider error metric", exc_info=True)


def record_provider_latency(latency_seconds: float) -> None:
    """Feed observed live-provider latency into the saved-time estimator."""
    global _provider_latency_ewma
    try:
        value = float(latency_seconds)
        if value <= 0:
            return
        with _LOCK:
            if _provider_latency_ewma is None:
                _provider_latency_ewma = value
            else:
                _provider_latency_ewma = 0.8 * _provider_latency_ewma + 0.2 * value
    except Exception:  # pragma: no cover
        logger.debug("Failed to record provider latency", exc_info=True)


def estimated_provider_latency_seconds() -> float:
    with _LOCK:
        if _provider_latency_ewma is not None and _provider_latency_ewma > 0:
            return _provider_latency_ewma
    return _DEFAULT_PROVIDER_LATENCY_SECONDS


_BREAKER_STATE_VALUES = {"closed": 0.0, "half_open": 1.0, "open": 2.0}


def record_circuit_breaker_state(provider: str, state: Any) -> None:
    try:
        if CIRCUIT_BREAKER_STATE is None:
            return
        provider_label = _provider_label(provider)
        state_name = getattr(state, "value", state)
        normalized = str(state_name).strip().lower()
        value = _BREAKER_STATE_VALUES.get(normalized, 0.0)
        CIRCUIT_BREAKER_STATE.labels(provider=provider_label).set(value)
        with _LOCK:
            _breaker_states[provider_label] = value
    except Exception:  # pragma: no cover
        logger.debug("Failed to record circuit breaker state", exc_info=True)


def clear_circuit_breaker_metrics() -> None:
    try:
        if CIRCUIT_BREAKER_STATE is not None:
            CIRCUIT_BREAKER_STATE.clear()
        with _LOCK:
            _breaker_states.clear()
    except Exception:  # pragma: no cover
        logger.debug("Failed to clear circuit breaker metrics", exc_info=True)


def refresh_circuit_breaker_metrics() -> None:
    """Pull current states from the breaker registry before a scrape."""
    try:
        from app.core.circuit_breaker import circuit_breaker_registry

        snapshot_fn = getattr(circuit_breaker_registry, "snapshot", None)
        if snapshot_fn is None:
            return
        for breaker in snapshot_fn():
            record_circuit_breaker_state(breaker.service_name, breaker.state)
    except Exception:  # pragma: no cover - fail-open
        logger.debug("Failed to refresh circuit breaker metrics", exc_info=True)


async def _probe_queue_depths(queues: tuple[str, ...]) -> list[int]:
    """Read Celery broker list lengths via Redis; raises on any failure."""
    import redis.asyncio as aioredis

    url = getattr(config, "CELERY_BROKER_URL", "") or ""
    if not url.startswith(("redis://", "rediss://", "unix://")):
        raise RuntimeError("CELERY_BROKER_URL is not Redis")
    client = aioredis.from_url(url, socket_connect_timeout=0.25, socket_timeout=0.25)
    try:
        values = await asyncio.wait_for(
            asyncio.gather(*(client.llen(queue) for queue in queues)),
            timeout=0.5,
        )
    finally:
        close = getattr(client, "aclose", None) or getattr(client, "close", None)
        if close is not None:
            result = close()
            if asyncio.iscoroutine(result):
                await result
    return [int(v or 0) for v in values]


async def refresh_queue_depth(queues: Iterable[str] | None = None) -> None:
    """Refresh ``echogate_queue_depth``; fail-open on broker errors/timeouts."""
    if not getattr(config, "METRICS_QUEUE_DEPTH_ENABLED", True):
        return
    if not getattr(config, "METRICS_ENABLED", True):
        return
    queue_names = tuple(queues) if queues is not None else ("celery",)
    if QUEUE_DEPTH is None:
        return
    try:
        depths = await _probe_queue_depths(queue_names)
        for queue, depth in zip(queue_names, depths, strict=False):
            QUEUE_DEPTH.labels(queue=queue).set(float(depth))
    except Exception as exc:
        logger.debug("Queue depth probe failed (ignored): %s", exc)

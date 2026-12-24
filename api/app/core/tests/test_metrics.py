"""Phase 7.1 Prometheus metrics tests.

Covers the scrape surface, bounded labels, fail-open initialization, and the
instrumentation hooks (HTTP middleware, cache layers, quota rejections,
provider errors/breaker state, and queue depth).
"""

from __future__ import annotations

import re
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import metrics as metrics_core
from app.core.circuit_breaker import CircuitBreaker, circuit_breaker_registry
from app.core.config import config
from app.main import app


def _sample_value(text: str, metric: str, labels: dict[str, str]) -> float:
    """Return the value of one Prometheus sample (0.0 if absent)."""
    wanted = ",".join(f'{key}="{value}"' for key, value in sorted(labels.items()))
    pattern = re.compile(
        rf"^{re.escape(metric)}\{{{re.escape(wanted)}\}} ([0-9eE.+-]+)$"
    )
    for line in text.splitlines():
        match = pattern.match(line)
        if match:
            return float(match.group(1))
    return 0.0


def test_metrics_endpoint_exposes_required_families():
    config.METRICS_ENABLED = True
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/metrics")

    assert resp.status_code == 200
    assert "text/plain" in resp.headers["content-type"]
    text = resp.text

    for family in (
        "echogate_http_requests_total",
        "echogate_http_request_duration_seconds",
        "echogate_http_errors_total",
        "echogate_cache_requests_total",
        "echogate_cache_hit_rate",
        "echogate_cache_time_saved_seconds_total",
        "echogate_cache_cost_saved_usd_total",
        "echogate_quota_rejections_total",
        "echogate_provider_errors_total",
        "echogate_circuit_breaker_state",
        "echogate_queue_depth",
    ):
        assert f"# TYPE {family}" in text, family

    # Queue depth is pre-initialized so dashboards/alerts always have a series.
    assert _sample_value(text, "echogate_queue_depth", {"queue": "celery"}) >= 0


def test_middleware_records_request_rate_errors_and_histogram():
    config.METRICS_ENABLED = True
    client = TestClient(app, raise_server_exceptions=False)
    before = client.get("/metrics").text
    before_ok = _sample_value(
        before,
        "echogate_http_requests_total",
        {"method": "GET", "path": "/live", "status": "200"},
    )
    before_404 = _sample_value(
        before,
        "echogate_http_errors_total",
        {"method": "GET", "path": "unmatched", "status": "404"},
    )

    assert client.get("/live").status_code == 200
    assert client.get("/does-not-exist").status_code == 404

    after = client.get("/metrics").text
    after_ok = _sample_value(
        after,
        "echogate_http_requests_total",
        {"method": "GET", "path": "/live", "status": "200"},
    )
    after_404 = _sample_value(
        after,
        "echogate_http_errors_total",
        {"method": "GET", "path": "unmatched", "status": "404"},
    )
    assert after_ok == before_ok + 1
    assert after_404 == before_404 + 1
    assert (
        'echogate_http_request_duration_seconds_count{method="GET",path="/live"} '
        in after
    )


def test_cache_hit_rate_and_savings_by_layer():
    metrics_core.record_cache_lookup("test_layer_a", hit=False)
    metrics_core.record_cache_lookup("test_layer_a", hit=True)
    metrics_core.record_cache_lookup("test_layer_a", hit=True)
    metrics_core.record_cache_savings(
        "test_layer_a", time_saved_seconds=1.5, cost_saved_usd=0.25
    )

    text = metrics_core.render_metrics().decode()
    assert (
        _sample_value(
            text,
            "echogate_cache_requests_total",
            {"layer": "test_layer_a", "result": "hit"},
        )
        == 2.0
    )
    assert (
        _sample_value(
            text,
            "echogate_cache_requests_total",
            {"layer": "test_layer_a", "result": "miss"},
        )
        == 1.0
    )
    assert _sample_value(
        text, "echogate_cache_hit_rate", {"layer": "test_layer_a"}
    ) == pytest.approx(2 / 3)
    assert _sample_value(
        text,
        "echogate_cache_time_saved_seconds_total",
        {"layer": "test_layer_a"},
    ) == pytest.approx(1.5)
    assert _sample_value(
        text,
        "echogate_cache_cost_saved_usd_total",
        {"layer": "test_layer_a"},
    ) == pytest.approx(0.25)


def test_quota_rejection_metric_records_reason():
    metrics_core.record_quota_rejection("test_reason")
    text = metrics_core.render_metrics().decode()
    assert (
        _sample_value(
            text, "echogate_quota_rejections_total", {"reason": "test_reason"}
        )
        >= 1.0
    )


@pytest.mark.asyncio
async def test_quota_service_rejection_increments_metric():
    from app.modules.llm_quota.llm_quota_model import LlmQuotaRule
    from app.modules.llm_quota.llm_quota_service import LlmQuotaService
    from app.modules.redis.redis_service import RedisService

    mock_redis = MagicMock(spec=RedisService)
    mock_redis.incr_with_ttl = AsyncMock(return_value=11)
    mock_redis.get = AsyncMock(return_value="0")
    mock_redis.remaining_ttl = AsyncMock(return_value=30)
    session = MagicMock()
    session.query.return_value.filter.return_value.all.return_value = [
        LlmQuotaRule(max_rpm=10, max_tpm=20000, is_active=True)
    ]
    service = LlmQuotaService(redis_service=mock_redis, db_session=session)

    before = _sample_value(
        metrics_core.render_metrics().decode(),
        "echogate_quota_rejections_total",
        {"reason": "rpm"},
    )
    with pytest.raises(HTTPException) as exc:
        await service.check_quota(api_key="key", provider="openai", model="gpt-4o-mini")
    assert exc.value.status_code == 429
    after = _sample_value(
        metrics_core.render_metrics().decode(),
        "echogate_quota_rejections_total",
        {"reason": "rpm"},
    )
    assert after == before + 1


def test_provider_error_and_breaker_state_metrics_are_bounded():
    provider_key = "provider-metrics-test#byok:credential-123"
    breaker = CircuitBreaker(provider_key, failure_threshold=2, recovery_timeout=60)
    breaker.record_failure(HTTPException(status_code=503, detail="upstream down"))

    text = metrics_core.render_metrics().decode()
    # Credential suffix never becomes a Prometheus label value.
    assert "credential-123" not in text
    assert (
        _sample_value(
            text,
            "echogate_provider_errors_total",
            {"provider": "provider-metrics-test", "error_type": "http_503"},
        )
        >= 1.0
    )
    assert (
        _sample_value(
            text,
            "echogate_circuit_breaker_state",
            {"provider": "provider-metrics-test"},
        )
        == 0.0
    )

    # Second consecutive failure trips the breaker open (state=2).
    breaker.record_failure(HTTPException(status_code=503, detail="upstream down"))
    assert breaker.state.value == "OPEN"
    text = metrics_core.render_metrics().decode()
    assert (
        _sample_value(
            text,
            "echogate_circuit_breaker_state",
            {"provider": "provider-metrics-test"},
        )
        == 2.0
    )

    # Reset clears state back to closed (0) and scrape refresh sees registry state.
    breaker.reset()
    assert (
        _sample_value(
            metrics_core.render_metrics().decode(),
            "echogate_circuit_breaker_state",
            {"provider": "provider-metrics-test"},
        )
        == 0.0
    )
    circuit_breaker_registry.reset_all()


@pytest.mark.asyncio
async def test_queue_depth_probe_updates_gauge_and_fails_open(monkeypatch):
    async def fake_probe(queues):
        return [7 for _ in queues]

    monkeypatch.setattr(metrics_core, "_probe_queue_depths", fake_probe)
    await metrics_core.refresh_queue_depth(["metrics-queue"])
    text = metrics_core.render_metrics().decode()
    assert (
        _sample_value(text, "echogate_queue_depth", {"queue": "metrics-queue"}) == 7.0
    )

    async def failing_probe(queues):
        raise RuntimeError("redis down")

    monkeypatch.setattr(metrics_core, "_probe_queue_depths", failing_probe)
    await metrics_core.refresh_queue_depth(["metrics-queue"])  # must not raise
    text = metrics_core.render_metrics().decode()
    assert (
        _sample_value(text, "echogate_queue_depth", {"queue": "metrics-queue"}) == 7.0
    )


def test_init_failure_is_fail_open_and_logged(monkeypatch):
    logged: list[str] = []
    monkeypatch.setattr(
        metrics_core.logger, "warning", lambda msg, *a, **k: logged.append(str(msg))
    )
    monkeypatch.setattr(metrics_core, "_METRICS_READY", False)
    monkeypatch.setattr(metrics_core, "_INIT_ERROR", None)

    def broken_build():
        raise RuntimeError("prometheus registry boom")

    monkeypatch.setattr(metrics_core, "_build_metrics", broken_build)

    assert metrics_core.init_metrics() is False
    assert any("Failed to initialize Prometheus metrics" in line for line in logged)
    assert metrics_core.render_metrics() == b"# echo-gate metrics unavailable\n"


def test_metrics_disabled_returns_404(monkeypatch):
    monkeypatch.setattr(config, "METRICS_ENABLED", False)
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/metrics").status_code == 404


def test_lifespan_metrics_init_failure_does_not_block_startup(monkeypatch):
    # The app lifespan wraps init_metrics; a failure there must be logged and
    # swallowed so startup proceeds. Verify the wrapper behavior directly by
    # entering the lifespan with a broken init and confirming no exception.
    from app import main as main_module

    monkeypatch.setattr(
        main_module.metrics_core,
        "init_metrics",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    class _DummyContainer:
        @classmethod
        async def initialize(cls):
            return None

        @classmethod
        async def shutdown(cls):
            return None

    monkeypatch.setattr(main_module, "DependencyContainer", _DummyContainer)
    monkeypatch.setattr(main_module, "schedule_anonymous_telemetry", lambda: None)
    monkeypatch.setattr(main_module, "init_telemetry", lambda *a, **k: None)
    monkeypatch.setattr(main_module, "reload_db_engine", lambda: None)

    import asyncio

    async def _enter():
        async with main_module.lifespan(app):
            return True

    assert asyncio.run(_enter()) is True


def test_metrics_endpoint_survives_probe_errors(monkeypatch):
    async def broken_queue():
        raise RuntimeError("queue probe failed")

    monkeypatch.setattr(metrics_core, "refresh_queue_depth", broken_queue)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert "echogate_http_requests_total" in resp.text

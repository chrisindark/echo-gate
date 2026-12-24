"""Contract checks for shipped observability assets (Phase 7.1)."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = ROOT / "deploy/observability/grafana/echo-gate-dashboard.json"
TEMPLATES = ROOT / "deploy/helm/echo-gate/charts/echo-gate-api/templates"
VALUES = ROOT / "deploy/helm/echo-gate/charts/echo-gate-api/values.yaml"

REQUIRED_METRICS = (
    "echogate_http_requests_total",
    "echogate_http_errors_total",
    "echogate_http_request_duration_seconds_bucket",
    "echogate_cache_requests_total",
    "echogate_cache_time_saved_seconds_total",
    "echogate_cache_cost_saved_usd_total",
    "echogate_quota_rejections_total",
    "echogate_provider_errors_total",
    "echogate_circuit_breaker_state",
    "echogate_queue_depth",
)


def test_grafana_dashboard_is_valid_json_and_covers_metrics():
    dashboard = json.loads(DASHBOARD.read_text())
    assert dashboard["title"].startswith("Echo Gate")
    assert dashboard["uid"] == "echo-gate-overview"
    assert len(dashboard["panels"]) >= 8
    exprs = "\n".join(
        target.get("expr", "")
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
    )
    for metric in REQUIRED_METRICS:
        assert metric in exprs, metric
    assert any(
        var.get("name") == "datasource" and var.get("type") == "datasource"
        for var in dashboard["templating"]["list"]
    )


def test_helm_servicemonitor_and_prometheusrule_assets():
    values = VALUES.read_text()
    for key in (
        "monitoring:",
        "serviceMonitor:",
        "prometheusRule:",
        "errorRateThreshold:",
        "breakerOpenFor:",
        "queueDepthThreshold:",
        "budgetExhaustionWindow:",
        "metricsEnabled:",
        "metricsQueueDepthEnabled:",
    ):
        assert key in values, key

    sm = (TEMPLATES / "servicemonitor.yaml").read_text()
    assert "kind: ServiceMonitor" in sm
    assert "apiVersion: monitoring.coreos.com/v1" in sm
    assert (
        'path: {{ .Values.monitoring.serviceMonitor.path | default "/metrics" }}' in sm
    )
    assert "monitoring.serviceMonitor.enabled" in sm

    rule = (TEMPLATES / "prometheusrule.yaml").read_text()
    assert "kind: PrometheusRule" in rule
    assert "apiVersion: monitoring.coreos.com/v1" in rule
    for alert in (
        "EchoGateHighErrorRate",
        "EchoGateCircuitBreakerOpen",
        "EchoGateQueueBacklog",
        "EchoGateBudgetExhausted",
    ):
        assert alert in rule, alert
    for metric in (
        "echogate_http_errors_total",
        "echogate_http_requests_total",
        "echogate_circuit_breaker_state",
        "echogate_queue_depth",
        "echogate_quota_rejections_total",
    ):
        assert metric in rule, metric

    helpers = (TEMPLATES / "_helpers.tpl").read_text()
    assert "METRICS_ENABLED" in helpers
    assert "METRICS_QUEUE_DEPTH_ENABLED" in helpers

from unittest.mock import MagicMock, patch

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.guards import api_key_auth_guard
from app.main import app
from app.modules.analytics.analytics_schema import (
    AnalyticsDashboardResponse,
    CachePerformanceResponse,
    EvaluationSummaryResponse,
    KpiSummaryResponse,
    LatencyComponentBreakdown,
    LatencyMetricsResponse,
    LatencyPercentiles,
)
from app.modules.analytics.analytics_service import AnalyticsService


@pytest.fixture
def mock_analytics_service():
    return MagicMock(spec=AnalyticsService)


def _tenant_auth(tenant_id: str):
    def authorize(request: Request):
        request.state.tenant_id = tenant_id
        return None

    return authorize


def test_analytics_controller_dashboard(mock_analytics_service):
    app.dependency_overrides[api_key_auth_guard] = _tenant_auth("t1")
    app.dependency_overrides[get_db] = lambda: MagicMock()

    mock_dashboard = AnalyticsDashboardResponse(
        kpis=KpiSummaryResponse(
            total_requests=100,
            total_cost=1.5,
            total_tokens=2500,
            avg_latency_ms=150.0,
            cache_hit_rate=0.4,
        ),
        time_series=[],
        cache_performance=CachePerformanceResponse(
            llm_calls=60,
            redis_exact=20,
            qdrant_exact=10,
            qdrant_semantic=10,
            total=100,
            cache_hit_percentage=40.0,
        ),
        model_breakdown=[],
        evaluations=EvaluationSummaryResponse(
            avg_relevance_score=4.5,
            avg_contradiction_score=0.1,
            avg_entailment_score=4.2,
            false_positive_rate=0.05,
            evaluated_count=50,
        ),
        top_intents=[],
        latency_metrics=LatencyMetricsResponse(
            total_requests=100,
            avg_latency_ms=150.0,
            percentiles=LatencyPercentiles(p50=120.0, p90=250.0, p95=300.0, p99=500.0),
            component_breakdown=LatencyComponentBreakdown(),
            by_routing_decision=[],
            time_series=[],
        ),
    )
    mock_analytics_service.get_dashboard_data.return_value = mock_dashboard

    with patch(
        "app.modules.analytics.analytics_controller.AnalyticsService",
        return_value=mock_analytics_service,
    ):
        client = TestClient(app)

        # GET /dashboard success
        resp = client.get("/api/v1/analytics/dashboard?time_range=1h&tenant_id=t1")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert resp.json()["response"]["kpis"]["total_requests"] == 100

        # Exception branch
        mock_analytics_service.get_dashboard_data.side_effect = RuntimeError("db crash")
        with pytest.raises(RuntimeError):
            client.get("/api/v1/analytics/dashboard")

    app.dependency_overrides.clear()


def test_analytics_controller_latency(mock_analytics_service):
    app.dependency_overrides[api_key_auth_guard] = _tenant_auth("t2")
    app.dependency_overrides[get_db] = lambda: MagicMock()

    mock_latency = LatencyMetricsResponse(
        total_requests=50,
        avg_latency_ms=100.0,
        percentiles=LatencyPercentiles(p50=80.0, p90=150.0, p95=200.0, p99=300.0),
        component_breakdown=LatencyComponentBreakdown(
            redis_exact_ms=5.0,
            rerank_ms=25.0,
            provider_ms=120.0,
        ),
        by_routing_decision=[],
        time_series=[],
    )
    mock_analytics_service.get_latency_metrics.return_value = mock_latency

    with patch(
        "app.modules.analytics.analytics_controller.AnalyticsService",
        return_value=mock_analytics_service,
    ):
        client = TestClient(app)

        # GET /latency success
        resp = client.get("/api/v1/analytics/latency?time_range=7d&tenant_id=t2")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert resp.json()["response"]["total_requests"] == 50

        # Exception branch
        mock_analytics_service.get_latency_metrics.side_effect = RuntimeError(
            "latency error"
        )
        with pytest.raises(RuntimeError):
            client.get("/api/v1/analytics/latency")

    app.dependency_overrides.clear()


def test_analytics_controller_metadata_group_by(mock_analytics_service):
    from app.modules.analytics.analytics_schema import (
        MetadataBreakdownItem,
        MetadataBreakdownResponse,
    )

    app.dependency_overrides[api_key_auth_guard] = _tenant_auth("t3")
    app.dependency_overrides[get_db] = lambda: MagicMock()

    mock_analytics_service.get_metadata_breakdown.return_value = (
        MetadataBreakdownResponse(
            group_by="customer_id",
            time_range="7d",
            items=[
                MetadataBreakdownItem(
                    value="cust-1",
                    group_by="customer_id",
                    requests=2,
                    total_cost=0.75,
                    total_tokens=150,
                    avg_latency_ms=60.0,
                    cache_hits=1,
                    cache_hit_rate=50.0,
                )
            ],
        )
    )

    with patch(
        "app.modules.analytics.analytics_controller.AnalyticsService",
        return_value=mock_analytics_service,
    ):
        client = TestClient(app)
        resp = client.get(
            "/api/v1/analytics/group-by?group_by=customer_id&time_range=7d&tenant_id=t3"
        )
        assert resp.status_code == 200
        body = resp.json()["response"]
        assert body["group_by"] == "customer_id"
        assert body["items"][0]["value"] == "cust-1"
        assert body["items"][0]["total_cost"] == 0.75
        assert body["items"][0]["avg_latency_ms"] == 60.0
        mock_analytics_service.get_metadata_breakdown.assert_called_once()
        assert (
            mock_analytics_service.get_metadata_breakdown.call_args.kwargs["group_by"]
            == "customer_id"
        )

        invalid = client.get("/api/v1/analytics/group-by?group_by=email")
        assert invalid.status_code == 422

    app.dependency_overrides.clear()


def test_analytics_controller_dashboard_forwards_group_by(mock_analytics_service):
    app.dependency_overrides[api_key_auth_guard] = _tenant_auth("t4")
    app.dependency_overrides[get_db] = lambda: MagicMock()
    mock_analytics_service.get_dashboard_data.side_effect = RuntimeError("stop")
    with patch(
        "app.modules.analytics.analytics_controller.AnalyticsService",
        return_value=mock_analytics_service,
    ):
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get("/api/v1/analytics/dashboard?group_by=workflow")
    assert resp.status_code == 500
    assert (
        mock_analytics_service.get_dashboard_data.call_args.kwargs["group_by"]
        == "workflow"
    )
    app.dependency_overrides.clear()

"""Analytics aggregation correctness.

The dashboard is a read-only roll-up over ``gateway_requests`` and
``llm_usage_logs``. These tests pin the arithmetic that operators act on —
hit rate, cost/token totals, percentiles, evaluation averages — plus tenant
scoping, so a query change cannot silently shift the numbers.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.modules.analytics.analytics_service import AnalyticsService
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.llm_usage.llm_usage_model import LlmUsageLog

START = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
END = datetime(2026, 1, 1, 11, 0, tzinfo=UTC)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()


def _seed(db):
    """Three gateway requests (one LLM, two cache hits) and two usage rows."""
    db.add_all(
        [
            GatewayRequestLog(
                query_text="live call",
                routing_decision="LLM",
                intent="weather",
                latency_ms=100,
                provider_latency_ms=80,
                cache_lookup_latency_ms=12,
                latency_breakdown={"provider_ms": 80, "cache_lookup_total_ms": 12},
                tenant_id="acme",
                created_at=datetime(2026, 1, 1, 10, 5, tzinfo=UTC),
                evaluation_status="EVALUATED",
                llm_relevance_score=0.8,
                llm_contradiction_score=0.1,
                llm_entailment_score=0.9,
                is_false_positive=True,
            ),
            GatewayRequestLog(
                query_text="redis hit",
                routing_decision="REDIS_EXACT",
                intent="general_query",
                latency_ms=20,
                cache_lookup_latency_ms=3,
                latency_breakdown={"cache_lookup_total_ms": 3, "redis_exact_ms": 3},
                tenant_id="acme",
                created_at=datetime(2026, 1, 1, 10, 20, tzinfo=UTC),
                evaluation_status="SKIPPED",
            ),
            GatewayRequestLog(
                query_text="semantic hit",
                routing_decision="QDRANT_SEMANTIC",
                intent="general_query",
                latency_ms=40,
                tenant_id="other",
                created_at=datetime(2026, 1, 1, 10, 40, tzinfo=UTC),
                evaluation_status="PENDING",
            ),
        ]
    )
    db.add_all(
        [
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=100,
                cost=0.5,
                created_at=datetime(2026, 1, 1, 10, 10, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=50,
                cost=0.25,
                created_at=datetime(2026, 1, 1, 10, 30, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="gemini",
                model="gemini-2.0-flash",
                caller_service_name="tests",
                tenant_id="other",
                total_tokens=10,
                cost=1.0,
                created_at=datetime(2026, 1, 1, 10, 45, tzinfo=UTC),
            ),
        ]
    )
    db.commit()


def test_kpis_and_hit_rate(session):
    _seed(session)
    data = AnalyticsService(session).get_dashboard_data(start_time=START, end_time=END)

    assert data.kpis.total_requests == 3
    assert data.kpis.total_tokens == 160
    assert data.kpis.total_cost == pytest.approx(1.75)
    assert data.kpis.avg_latency_ms == pytest.approx(53.33, abs=0.01)
    # 2 of 3 requests were answered from cache.
    assert data.kpis.cache_hit_rate == pytest.approx(66.67, abs=0.01)


def test_cache_performance_splits_by_layer(session):
    _seed(session)
    perf = (
        AnalyticsService(session)
        .get_dashboard_data(start_time=START, end_time=END)
        .cache_performance
    )

    assert perf.llm_calls == 1
    assert perf.redis_exact == 1
    assert perf.qdrant_semantic == 1
    assert perf.qdrant_exact == 0
    assert perf.total == 3
    assert perf.cache_hit_percentage == pytest.approx(66.67, abs=0.01)
    # Cache hits and LLM calls must partition the total exactly.
    assert (
        perf.llm_calls + perf.redis_exact + perf.qdrant_exact + perf.qdrant_semantic
        == perf.total
    )


def test_model_breakdown_groups_by_model_and_provider(session):
    _seed(session)
    rows = (
        AnalyticsService(session)
        .get_dashboard_data(start_time=START, end_time=END)
        .model_breakdown
    )

    by_model = {row.model: row for row in rows}
    assert set(by_model) == {"gpt-4o-mini", "gemini-2.0-flash"}
    assert by_model["gpt-4o-mini"].provider == "openai"
    assert by_model["gpt-4o-mini"].requests == 2
    assert by_model["gpt-4o-mini"].total_tokens == 150
    assert by_model["gpt-4o-mini"].total_cost == pytest.approx(0.75)
    assert by_model["gemini-2.0-flash"].provider == "gemini"


def test_time_series_buckets_sum_to_totals(session):
    _seed(session)
    points = (
        AnalyticsService(session)
        .get_dashboard_data(start_time=START, end_time=END)
        .time_series
    )

    # A one-hour window is bucketed in five-minute steps.
    assert len(points) == 12
    assert sum(p.requests for p in points) == 3
    assert sum(p.tokens for p in points) == 160
    assert sum(p.cost for p in points) == pytest.approx(1.75)


def test_time_series_buckets_carry_cache_hits(session):
    """Each bucket must expose hits, so hit rate over time needs no second call."""
    _seed(session)
    data = AnalyticsService(session).get_dashboard_data(start_time=START, end_time=END)

    points = data.time_series
    assert sum(p.cache_hits for p in points) == 2
    assert sum(p.llm_calls for p in points) == 1
    # Buckets must partition the same way the window-level donut does.
    assert sum(p.cache_hits for p in points) == (
        data.cache_performance.total - data.cache_performance.llm_calls
    )
    assert all(p.cache_hits + p.llm_calls == p.requests for p in points)

    # The seed puts the LLM call at 10:05 and the hits at 10:20 / 10:40.
    by_label = {p.date_label: p for p in points}
    assert by_label["2026-01-01T10:05:00+00:00"].requests == 1
    assert by_label["2026-01-01T10:05:00+00:00"].cache_hits == 0
    assert by_label["2026-01-01T10:20:00+00:00"].cache_hits == 1
    assert by_label["2026-01-01T10:40:00+00:00"].cache_hits == 1


def test_evaluation_summary_only_counts_evaluated_rows(session):
    _seed(session)
    evals = (
        AnalyticsService(session)
        .get_dashboard_data(start_time=START, end_time=END)
        .evaluations
    )

    assert evals.evaluated_count == 1
    assert evals.avg_relevance_score == pytest.approx(0.8)
    assert evals.avg_contradiction_score == pytest.approx(0.1)
    assert evals.avg_entailment_score == pytest.approx(0.9)
    assert evals.false_positive_rate == pytest.approx(100.0)


def test_top_intents_are_ranked(session):
    _seed(session)
    intents = (
        AnalyticsService(session)
        .get_dashboard_data(start_time=START, end_time=END)
        .top_intents
    )

    assert [(i.intent, i.count) for i in intents] == [
        ("general_query", 2),
        ("weather", 1),
    ]


def test_latency_percentiles_and_component_breakdown(session):
    _seed(session)
    latency = (
        AnalyticsService(session)
        .get_dashboard_data(start_time=START, end_time=END)
        .latency_metrics
    )

    assert latency.total_requests == 3
    assert latency.avg_latency_ms == pytest.approx(53.33, abs=0.01)
    # Interpolated over the sorted samples [20, 40, 100].
    assert latency.percentiles.p50 == pytest.approx(40.0)
    assert latency.percentiles.p90 == pytest.approx(88.0)
    assert latency.percentiles.p95 == pytest.approx(94.0)
    assert latency.percentiles.p99 == pytest.approx(98.8)

    assert latency.component_breakdown.redis_exact_ms == pytest.approx(3.0)
    assert latency.component_breakdown.provider_ms == pytest.approx(80.0)
    # cache_lookup_total_ms averages the two rows that reported it: (12 + 3) / 2.
    assert latency.component_breakdown.cache_lookup_total_ms == pytest.approx(7.5)

    by_decision = {row.routing_decision: row for row in latency.by_routing_decision}
    assert by_decision["LLM"].count == 1
    assert by_decision["LLM"].avg_latency_ms == pytest.approx(100.0)
    assert by_decision["REDIS_EXACT"].avg_latency_ms == pytest.approx(20.0)


def test_tenant_scope_excludes_other_tenants(session):
    _seed(session)
    data = AnalyticsService(session).get_dashboard_data(
        start_time=START, end_time=END, tenant_id="acme"
    )

    assert data.kpis.total_requests == 2
    assert data.kpis.total_tokens == 150
    assert data.kpis.total_cost == pytest.approx(0.75)
    assert data.cache_performance.total == 2
    assert data.cache_performance.llm_calls == 1
    assert {row.model for row in data.model_breakdown} == {"gpt-4o-mini"}
    assert sum(p.requests for p in data.time_series) == 2


def test_empty_window_returns_zeros_not_errors(session):
    data = AnalyticsService(session).get_dashboard_data(start_time=START, end_time=END)

    assert data.kpis.total_requests == 0
    assert data.kpis.cache_hit_rate == 0.0
    assert data.kpis.avg_latency_ms == 0.0
    assert data.cache_performance.total == 0
    assert data.cache_performance.cache_hit_percentage == 0.0
    assert data.model_breakdown == []
    assert data.top_intents == []
    assert data.evaluations.evaluated_count == 0
    assert data.evaluations.false_positive_rate == 0.0
    assert data.latency_metrics.total_requests == 0
    assert data.latency_metrics.avg_latency_ms == 0.0
    assert data.latency_metrics.percentiles.p50 is None
    assert all(point.requests == 0 for point in data.time_series)


def test_multiday_time_series_aggregation(session):
    start_7d = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    end_7d = datetime(2026, 1, 8, 0, 0, tzinfo=UTC)

    session.add(
        GatewayRequestLog(
            query_text="multiday query",
            routing_decision="REDIS_EXACT",
            created_at=datetime(2026, 1, 3, 12, 0, tzinfo=UTC),
        )
    )
    session.add(
        LlmUsageLog(
            service_name="openai",
            model="gpt-4o-mini",
            caller_service_name="chat",
            cost=0.05,
            total_tokens=100,
            created_at=datetime(2026, 1, 3, 12, 0, tzinfo=UTC),
        )
    )
    session.commit()

    service = AnalyticsService(session)
    data = service.get_dashboard_data(start_time=start_7d, end_time=end_7d)
    assert len(data.time_series) == 8  # 8 days inclusive
    day_with_data = next(
        (p for p in data.time_series if p.date_label == "2026-01-03"), None
    )
    assert day_with_data is not None
    assert day_with_data.requests == 1
    assert day_with_data.cost == 0.05
    assert day_with_data.cache_hits == 1


def test_latency_metrics_duration_buckets(session):
    from datetime import timedelta

    _seed(session)
    service = AnalyticsService(session)

    # Test each duration branch
    base = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    durations = [
        timedelta(hours=2),  # <= 3h
        timedelta(hours=5),  # <= 6h
        timedelta(hours=10),  # <= 12h
        timedelta(hours=20),  # <= 1d
        timedelta(days=2),  # <= 3d
        timedelta(days=5),  # <= 7d
        timedelta(days=10),  # <= 14d
        timedelta(days=20),  # > 14d
    ]
    for dur in durations:
        lat = service.get_latency_metrics(start_time=base, end_time=base + dur)
        assert lat.total_requests >= 0
        assert len(lat.time_series) > 0


# --- bounded metadata group-by ---------------------------------------------


def _seed_metadata(session):
    """Two tenants, four tags, plus one untagged usage/trace pair each."""
    common = {
        "app": "checkout",
        "agent": "billing",
        "workflow": "refund",
        "customer_id": "cust-1",
    }
    support = {
        "app": "support",
        "agent": "helpdesk",
        "workflow": "ticket",
        "customer_id": "cust-2",
    }
    session.add_all(
        [
            GatewayRequestLog(
                query_text="llm checkout",
                routing_decision="LLM",
                latency_ms=100,
                tenant_id="acme",
                metadata_=common,
                created_at=datetime(2026, 1, 1, 10, 5, tzinfo=UTC),
            ),
            GatewayRequestLog(
                query_text="cache checkout",
                routing_decision="REDIS_EXACT",
                latency_ms=20,
                tenant_id="acme",
                metadata_=common,
                created_at=datetime(2026, 1, 1, 10, 6, tzinfo=UTC),
            ),
            GatewayRequestLog(
                query_text="support",
                routing_decision="LLM",
                latency_ms=40,
                tenant_id="acme",
                metadata_=support,
                created_at=datetime(2026, 1, 1, 10, 7, tzinfo=UTC),
            ),
            GatewayRequestLog(
                query_text="untagged",
                routing_decision="LLM",
                latency_ms=10,
                tenant_id="acme",
                created_at=datetime(2026, 1, 1, 10, 8, tzinfo=UTC),
            ),
            GatewayRequestLog(
                query_text="other tenant",
                routing_decision="LLM",
                latency_ms=999,
                tenant_id="other",
                metadata_={**common, "app": "other-app"},
                created_at=datetime(2026, 1, 1, 10, 9, tzinfo=UTC),
            ),
        ]
    )
    session.add_all(
        [
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                metadata_=common,
                total_tokens=100,
                cost=0.5,
                created_at=datetime(2026, 1, 1, 10, 10, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                metadata_=common,
                total_tokens=50,
                cost=0.25,
                created_at=datetime(2026, 1, 1, 10, 11, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                metadata_=support,
                total_tokens=10,
                cost=0.1,
                created_at=datetime(2026, 1, 1, 10, 12, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=5,
                cost=0.05,
                created_at=datetime(2026, 1, 1, 10, 13, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="other",
                metadata_={**common, "app": "other-app"},
                total_tokens=999,
                cost=9.0,
                created_at=datetime(2026, 1, 1, 10, 14, tzinfo=UTC),
            ),
        ]
    )
    session.commit()


def test_metadata_breakdown_splits_spend_and_latency_by_app(session):
    _seed_metadata(session)
    data = AnalyticsService(session).get_dashboard_data(
        start_time=START, end_time=END, tenant_id="acme", group_by="app"
    )

    assert data.metadata_group_by == "app"
    by_value = {item.value: item for item in data.metadata_breakdown}
    assert set(by_value) == {"checkout", "support", None}

    checkout = by_value["checkout"]
    assert checkout.requests == 2
    assert checkout.total_cost == pytest.approx(0.75)
    assert checkout.total_tokens == 150
    assert checkout.avg_latency_ms == pytest.approx(60.0)
    assert checkout.cache_hits == 1
    assert checkout.cache_hit_rate == pytest.approx(50.0)

    support = by_value["support"]
    assert support.requests == 1
    assert support.total_cost == pytest.approx(0.1)
    assert support.total_tokens == 10
    assert support.avg_latency_ms == pytest.approx(40.0)
    assert support.cache_hits == 0

    untagged = by_value[None]
    assert untagged.requests == 1
    assert untagged.total_cost == pytest.approx(0.05)
    assert untagged.avg_latency_ms == pytest.approx(10.0)

    # Other tenant rows never bleed into the acme grouping.
    assert "other-app" not in by_value
    assert data.metadata_breakdown[0].value == "checkout"  # most spend first


@pytest.mark.parametrize(
    "tag,expected_values",
    [
        ("agent", {"billing", "helpdesk", None}),
        ("workflow", {"refund", "ticket", None}),
        ("customer_id", {"cust-1", "cust-2", None}),
    ],
)
def test_metadata_breakdown_supports_each_bounded_tag(session, tag, expected_values):
    _seed_metadata(session)
    response = AnalyticsService(session).get_metadata_breakdown(
        group_by=tag, start_time=START, end_time=END, tenant_id="acme"
    )
    assert response.group_by == tag
    assert {item.value for item in response.items} == expected_values
    assert all(item.group_by == tag for item in response.items)


def test_metadata_breakdown_rejects_unbounded_group_by(session):
    with pytest.raises(ValueError, match="Unsupported metadata group_by"):
        AnalyticsService(session).get_metadata_breakdown(group_by="email")


def test_dashboard_can_omit_metadata_breakdown(session):
    _seed_metadata(session)
    data = AnalyticsService(session).get_dashboard_data(
        start_time=START, end_time=END, tenant_id="acme", group_by=None
    )
    assert data.metadata_group_by is None
    assert data.metadata_breakdown == []


# --- unpriced bucket (cost_known=false) ------------------------------------


def test_unpriced_bucket_surfaces_cost_unknown_requests(session):
    session.add_all(
        [
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=100,
                cost=0.2,
                extra_metadata={"cost_known": True},
                created_at=datetime(2026, 1, 1, 10, 1, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="mystery",
                model="mystery-model",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=40,
                cost=0.0,
                created_at=datetime(2026, 1, 1, 10, 2, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="groq",
                model="llama-unpriced",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=30,
                cost=0.0,
                created_at=datetime(2026, 1, 1, 10, 3, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openai",
                model="gpt-4o-mini",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=10,
                cost=0.0,
                extra_metadata={"cost_known": False},
                created_at=datetime(2026, 1, 1, 10, 4, tzinfo=UTC),
            ),
            # Explicit zero price in the catalog is known-priced, not unpriced.
            LlmUsageLog(
                service_name="ollama",
                model="llama3",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=20,
                cost=0.0,
                created_at=datetime(2026, 1, 1, 10, 5, tzinfo=UTC),
            ),
            LlmUsageLog(
                service_name="openrouter",
                model="openrouter/free",
                caller_service_name="tests",
                tenant_id="acme",
                total_tokens=5,
                cost=0.0,
                created_at=datetime(2026, 1, 1, 10, 6, tzinfo=UTC),
            ),
            # Other tenant's unpriced row must not leak into the acme bucket.
            LlmUsageLog(
                service_name="mystery",
                model="mystery-model",
                caller_service_name="tests",
                tenant_id="other",
                total_tokens=999,
                cost=0.0,
                created_at=datetime(2026, 1, 1, 10, 7, tzinfo=UTC),
            ),
        ]
    )
    session.commit()
    data = AnalyticsService(session).get_dashboard_data(
        start_time=START, end_time=END, tenant_id="acme", group_by=None
    )

    assert data.unpriced.requests == 3
    assert data.unpriced.total_tokens == 80
    by_model = {item.model: item for item in data.unpriced.models}
    assert set(by_model) == {"mystery-model", "llama-unpriced", "gpt-4o-mini"}
    assert by_model["mystery-model"].provider == "mystery"
    assert by_model["mystery-model"].requests == 1
    assert by_model["mystery-model"].total_tokens == 40
    assert by_model["gpt-4o-mini"].requests == 1

    assert data.kpis.unpriced_requests == 3
    assert data.kpis.unpriced_tokens == 80
    # Known spend is still only the priced usage; unpriced rows add no fake $0.
    assert data.kpis.total_cost == pytest.approx(0.2)

    breakdown = {(item.provider, item.model): item for item in data.model_breakdown}
    assert breakdown[("mystery", "mystery-model")].cost_known is False
    assert breakdown[("groq", "llama-unpriced")].cost_known is False
    assert breakdown[("ollama", "llama3")].cost_known is True
    assert breakdown[("openrouter", "openrouter/free")].cost_known is True
    assert breakdown[("openai", "gpt-4o-mini")].cost_known is True


def test_unpriced_bucket_is_empty_when_all_usage_is_priced(session):
    _seed_metadata(session)
    data = AnalyticsService(session).get_dashboard_data(
        start_time=START, end_time=END, tenant_id="acme", group_by=None
    )
    assert data.unpriced.requests == 0
    assert data.unpriced.total_tokens == 0
    assert data.unpriced.models == []
    assert data.kpis.unpriced_requests == 0

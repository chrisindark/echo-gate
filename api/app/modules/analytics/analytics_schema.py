from datetime import datetime

from pydantic import BaseModel, Field


class KpiSummaryResponse(BaseModel):
    total_requests: int
    total_cost: float
    total_tokens: int
    avg_latency_ms: float
    cache_hit_rate: float
    # Requests whose model/provider has no catalog price are excluded from
    # known spend and surfaced explicitly in the ``unpriced`` bucket.
    unpriced_requests: int = 0
    unpriced_tokens: int = 0


class TimeSeriesDataPoint(BaseModel):
    date_label: str  # e.g., "2023-10-01"
    requests: int
    cost: float
    tokens: int
    # Cache hits within the bucket, so the dashboard can chart hit rate over
    # time without a second request. A hit is any routing decision other than
    # `LLM`, matching `CachePerformanceResponse.cache_hit_percentage`.
    cache_hits: int = 0
    llm_calls: int = 0


class CachePerformanceResponse(BaseModel):
    llm_calls: int
    redis_exact: int
    qdrant_exact: int
    qdrant_semantic: int
    total: int
    cache_hit_percentage: float


class ModelBreakdownItem(BaseModel):
    model: str
    provider: str
    requests: int
    total_cost: float
    total_tokens: int
    cost_known: bool = True


class UnpricedModelItem(BaseModel):
    provider: str
    model: str
    requests: int = 0
    total_tokens: int = 0
    total_cost: float = 0.0


class UnpricedBucketResponse(BaseModel):
    """Explicit bucket for ``cost_known=false`` usage.

    These rows have no catalog price, so their recorded cost is not a real $0;
    surfacing them separately keeps them from silently disappearing into the
    known-spend totals.
    """

    requests: int = 0
    total_tokens: int = 0
    models: list[UnpricedModelItem] = Field(default_factory=list)


class EvaluationSummaryResponse(BaseModel):
    avg_relevance_score: float | None
    avg_contradiction_score: float | None
    avg_entailment_score: float | None = None
    false_positive_rate: float | None
    evaluated_count: int


class PromptBreakdownItem(BaseModel):
    """Per-system-prompt cost attribution.

    ``prompt_hash`` is the SHA-256 of the system prompt (``None`` for rows
    written before the column existed and not yet backfilled). Because a system
    prompt usually identifies one downstream application or workflow, this is
    the per-application cost view that needs no caller tagging.
    """

    prompt_hash: str | None = None
    requests: int
    total_cost: float
    total_tokens: int


class MetadataBreakdownItem(BaseModel):
    """Spend and latency for one value of a bounded metadata tag.

    ``value`` is ``None`` for requests whose metadata omitted the tag (or was
    absent); it is included so the buckets account for the whole window.
    """

    value: str | None = None
    group_by: str
    requests: int = 0
    total_cost: float = 0.0
    total_tokens: int = 0
    avg_latency_ms: float = 0.0
    cache_hits: int = 0
    cache_hit_rate: float = 0.0


class MetadataBreakdownResponse(BaseModel):
    group_by: str
    time_range: str | None = None
    items: list[MetadataBreakdownItem]


class TopIntentItem(BaseModel):
    intent: str
    count: int


class LatencyComponentBreakdown(BaseModel):
    redis_exact_ms: float | None = None
    qdrant_exact_ms: float | None = None
    intent_classify_ms: float | None = None
    embedding_gen_ms: float | None = None
    qdrant_dense_ms: float | None = None
    qdrant_rrf_ms: float | None = None
    rerank_ms: float | None = None
    cache_lookup_total_ms: float | None = None
    provider_ms: float | None = None
    cache_write_ms: float | None = None
    total_ms: float | None = None


class LatencyPercentiles(BaseModel):
    p50: float | None = None
    p90: float | None = None
    p95: float | None = None
    p99: float | None = None


class LatencyByRoutingDecision(BaseModel):
    routing_decision: str
    count: int
    avg_latency_ms: float
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None


class LatencyTimeSeriesPoint(BaseModel):
    time_label: str
    timestamp: datetime
    avg_total_latency_ms: float
    avg_provider_latency_ms: float | None = None
    avg_cache_lookup_latency_ms: float | None = None
    requests: int


class LatencyMetricsResponse(BaseModel):
    time_range: str | None = None
    total_requests: int
    avg_latency_ms: float
    avg_provider_latency_ms: float | None = None
    avg_cache_lookup_latency_ms: float | None = None
    percentiles: LatencyPercentiles
    component_breakdown: LatencyComponentBreakdown
    by_routing_decision: list[LatencyByRoutingDecision]
    time_series: list[LatencyTimeSeriesPoint]


class AnalyticsDashboardResponse(BaseModel):
    kpis: KpiSummaryResponse
    time_series: list[TimeSeriesDataPoint]
    cache_performance: CachePerformanceResponse
    model_breakdown: list[ModelBreakdownItem]
    prompt_breakdown: list[PromptBreakdownItem] = []
    metadata_group_by: str | None = None
    metadata_breakdown: list[MetadataBreakdownItem] = []
    unpriced: UnpricedBucketResponse = Field(default_factory=UnpricedBucketResponse)
    evaluations: EvaluationSummaryResponse
    top_intents: list[TopIntentItem]
    latency_metrics: LatencyMetricsResponse | None = None

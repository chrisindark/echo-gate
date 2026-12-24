from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RoutingDecision(str, Enum):
    LLM = "LLM"
    REDIS_EXACT = "REDIS_EXACT"
    QDRANT_EXACT = "QDRANT_EXACT"
    QDRANT_SEMANTIC = "QDRANT_SEMANTIC"
    QDRANT_FAST = "QDRANT_FAST"
    GUARDRAIL_BLOCKED = "GUARDRAIL_BLOCKED"
    EMBEDDINGS = "EMBEDDINGS"
    RERANK = "RERANK"


class EvaluationStatus(str, Enum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    EVALUATED = "EVALUATED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


class LatencyBreakdown(BaseModel):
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


class GatewayRequestLogBase(BaseModel):
    query_text: str
    response_text: str | None = None
    routing_decision: RoutingDecision
    provider: str | None = None
    model: str | None = None
    point_id: str | None = None
    exact_hash: str | None = None
    intent: str | None = None
    core_operation: str | None = None
    core_subject: str | None = None
    subject_modifier: str | None = None
    action_modifier: str | None = None
    rerank_score: float | None = None
    score_breakdown: dict[str, Any] | None = None
    latency_ms: int | None = None
    provider_latency_ms: int | None = None
    cache_lookup_latency_ms: int | None = None
    latency_breakdown: LatencyBreakdown | dict[str, Any] | None = None
    user_id: str | None = None
    tenant_id: str | None = None
    session_id: str | None = None
    conversation_id: str | None = None
    error_message: str | None = None
    # Attribution: correlation/request id, OpenTelemetry trace id, and bounded
    # caller-supplied metadata (customer id, feature, environment).
    request_id: str | None = None
    trace_id: str | None = None
    metadata_: dict[str, Any] | None = Field(
        default=None,
        validation_alias="metadata",
        serialization_alias="metadata",
    )

    model_config = ConfigDict(
        from_attributes=True, populate_by_name=True, serialize_by_alias=True
    )

    @model_validator(mode="before")
    @classmethod
    def _read_mapped_metadata(cls, data: Any) -> Any:
        # ``metadata`` is a reserved attribute on SQLAlchemy declarative classes
        # (``Base.metadata``), so ``getattr(orm_obj, "metadata")`` resolves to
        # the MetaData instance instead of the mapped column. Rebuild a plain
        # dict with the mapped ``metadata_`` value under the API alias.
        if isinstance(data, dict) or not hasattr(data, "metadata_"):
            return data
        mapped = {
            key: value for key, value in vars(data).items() if not key.startswith("_")
        }
        mapped["metadata"] = getattr(data, "metadata_", None)
        return mapped


class GatewayRequestLogCreate(GatewayRequestLogBase):
    evaluation_status: EvaluationStatus = EvaluationStatus.PENDING


class GatewayRequestLogUpdate(BaseModel):
    evaluation_status: EvaluationStatus | None = None
    llm_relevance_score: float | None = None
    llm_contradiction_score: float | None = None
    llm_entailment_score: float | None = None
    is_false_positive: bool | None = None
    error_message: str | None = None


class GatewayRequestLogResponse(GatewayRequestLogBase):
    id: int
    created_at: datetime
    updated_at: datetime
    evaluation_status: str
    llm_relevance_score: float | None = None
    llm_contradiction_score: float | None = None
    llm_entailment_score: float | None = None
    is_false_positive: bool | None = None
    error_message: str | None = None


class GatewayRequestLogsPaginatedResponse(BaseModel):
    items: list[GatewayRequestLogResponse]
    total: int
    skip: int
    limit: int

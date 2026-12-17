from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, Numeric, String, Text

from app.core.database import Base


class LlmUsageLog(Base):
    __tablename__ = "llm_usage_logs"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    service_name = Column(
        String, index=True, nullable=False
    )  # e.g., 'openai', 'anthropic', 'google'
    model = Column(
        String, index=True, nullable=False
    )  # e.g., 'gpt-3.5-turbo', 'claude-3', 'gemini-2.0'
    caller_service_name = Column(
        String, index=True, nullable=False
    )  # e.g., 'fastapi microservice', 'nestjs microservice'

    user_id = Column(String(100), index=True, nullable=True)
    tenant_id = Column(String(100), index=True, nullable=True)
    session_id = Column(String(100), index=True, nullable=True)
    conversation_id = Column(String(100), index=True, nullable=True)

    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)
    cache_read_tokens = Column(
        Integer, default=0
    )  # Gateway cache hits (Echo Gate semantic cache)
    cache_creation_tokens = Column(Integer, default=0)  # Gateway cache writes
    # Provider-native ("upstream") prompt-cache accounting. Kept separate from
    # the gateway cache columns above so cost attribution never conflates the
    # two. `upstream_cached_tokens` is the OpenAI/Gemini subset of prompt
    # tokens; the Anthropic fields are reported outside `input_tokens`.
    upstream_cached_tokens = Column(Integer, default=0)
    upstream_cache_read_input_tokens = Column(Integer, default=0)
    upstream_cache_creation_input_tokens = Column(Integer, default=0)

    cost = Column(Numeric(precision=12, scale=6), default=0.000000)
    cost_calculated = Column(Boolean, default=False, server_default="false", index=True)

    latency_ms = Column(
        Integer, nullable=True
    )  # Round-trip execution time in milliseconds
    status_code = Column(
        Integer, nullable=True
    )  # HTTP status code (e.g., 200, 429, 500)
    is_success = Column(Boolean, default=True, index=True)
    error_message = Column(
        Text, nullable=True
    )  # Captured error details if the call failed
    finish_reason = Column(
        String(50), nullable=True
    )  # e.g., 'stop', 'length', 'content_filter'

    temperature = Column(Numeric(precision=3, scale=2), nullable=True)
    max_tokens = Column(Integer, nullable=True)

    input_text = Column(Text, nullable=True)
    output_text = Column(Text, nullable=True)

    # SHA-256 of the *system* prompt only (not the full conversation), so usage
    # can be attributed per downstream application/workflow without explicit
    # caller tagging. Opaque and one-way: no prompt text is duplicated here.
    # Nullable for rows written before the column existed (backfilled by
    # `python -m app.scripts.backfill_prompt_hashes`).
    prompt_hash = Column(String(64), nullable=True, index=True)

    # Attribution metadata: request_id (correlation ID) joins a usage record to
    # its gateway request, trace_id is the OpenTelemetry trace id, and metadata
    # is a bounded caller-supplied attribution object (customer id, feature,
    # environment). Never free-form prompt text.
    request_id = Column(String(64), index=True, nullable=True)
    trace_id = Column(String(64), index=True, nullable=True)
    metadata_ = Column("metadata", JSON, nullable=True)

    extra_metadata = Column(JSON, nullable=True)

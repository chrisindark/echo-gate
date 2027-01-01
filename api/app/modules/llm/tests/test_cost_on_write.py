"""Cost is computed inline on the usage write path (no worker required).

Without a Celery worker the old write path stored ``cost=0.0`` and left
``cost_calculated=False`` for the periodic job, so spend read ``$0``. These
tests pin the write-path behaviour: priced and unpriced rows, failed calls,
BYOK metadata, prompt-cache pricing, and that the backfill job has nothing left
to do for freshly written rows.
"""

from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.pricing import calculate_cost
from app.modules.chat.chat_schema import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    PromptTokensDetails,
    Usage,
)
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.llm_usage.llm_usage_model import LlmUsageLog
from app.modules.llm_usage.llm_usage_service import LlmUsageService
from app.modules.llm_usage.tasks import execute_process_uncalculated_costs_job
from app.modules.provider_credentials.provider_credentials_service import (
    ResolvedProviderCredential,
)

CLAUDE_MODEL = "claude-3-5-sonnet-20241022"


@pytest.fixture
def usage_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _request(model="gpt-4o-mini", service="openai") -> ChatCompletionRequest:
    return ChatCompletionRequest(
        service_name=service,
        model=model,
        messages=[ChatMessage(role="user", content="hello")],
    )


def _response(model="gpt-4o-mini", usage=None) -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id="chatcmpl-cost",
        created=1,
        model=model,
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content="world"),
                finish_reason="stop",
            )
        ],
        usage=usage or Usage(prompt_tokens=100, completion_tokens=20, total_tokens=120),
    )


def _router(usage_service: LlmUsageService) -> LlmRouterService:
    return LlmRouterService(
        llm_provider_service=MagicMock(),
        embedding_service=None,
        llm_cache_service=None,
        redis_service=None,
        reranker_service=None,
        intent_classifier_service=None,
        entity_extractor_service=None,
        llm_usage_service=usage_service,
    )


def _persist(session) -> list[LlmUsageLog]:
    session.expire_all()
    return list(session.execute(select(LlmUsageLog).order_by(LlmUsageLog.id)).scalars())


async def _log(router, request, response, **kwargs):
    await router._log_usage(
        request=request,
        response=response,
        service_name=request.service_name,
        start_time=0.0,
        exact_hash="hash-cost",
        model=kwargs.pop("model", request.model),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_priced_success_persists_inline_cost(usage_db):
    service = LlmUsageService(db_session=usage_db, db_session_read=usage_db)
    router = _router(service)
    request = _request()

    await _log(router, request, _response())

    rows = _persist(usage_db)
    assert len(rows) == 1
    row = rows[0]
    expected = calculate_cost("openai", "gpt-4o-mini", 100, 20)
    assert expected > 0
    assert float(row.cost) == pytest.approx(expected)
    assert row.cost_calculated is True
    assert row.extra_metadata["cost_known"] is True


@pytest.mark.asyncio
async def test_prompt_cache_tokens_use_max_of_cached_and_cache_read(usage_db):
    service = LlmUsageService(db_session=usage_db, db_session_read=usage_db)
    router = _router(service)
    request = _request(service="claude", model=CLAUDE_MODEL)
    response = _response(
        model=CLAUDE_MODEL,
        usage=Usage(
            prompt_tokens=100,
            completion_tokens=10,
            total_tokens=110,
            prompt_tokens_details=PromptTokensDetails(cached_tokens=40),
            cache_read_input_tokens=30,
            cache_creation_input_tokens=20,
        ),
    )

    await _log(router, request, response)

    row = _persist(usage_db)[0]
    expected = calculate_cost(
        "claude",
        CLAUDE_MODEL,
        100,
        10,
        cache_read_tokens=40,
        cache_creation_tokens=20,
    )
    assert float(row.cost) == pytest.approx(expected)
    assert row.cost_calculated is True
    # Gateway semantic-cache columns are untouched by upstream cache accounting.
    assert row.cache_read_tokens == 0
    assert row.cache_creation_tokens == 110
    assert row.upstream_cached_tokens == 40
    assert row.upstream_cache_read_input_tokens == 30
    assert row.upstream_cache_creation_input_tokens == 20


@pytest.mark.asyncio
async def test_unpriced_model_persists_zero_cost_and_cost_known_false(usage_db):
    service = LlmUsageService(db_session=usage_db, db_session_read=usage_db)
    router = _router(service)
    request = _request(service="mystery", model="mystery-model")

    await _log(router, request, _response(model="mystery-model"))

    row = _persist(usage_db)[0]
    assert float(row.cost) == 0.0
    assert row.cost_calculated is True
    assert row.extra_metadata["cost_known"] is False


@pytest.mark.asyncio
async def test_byok_metadata_kept_plus_cost_known(usage_db):
    service = LlmUsageService(db_session=usage_db, db_session_read=usage_db)
    router = _router(service)
    request = _request()
    request._byok_credential = ResolvedProviderCredential(
        credential_id=9,
        tenant_id="tenant-a",
        provider="openai",
        label="prod",
        key_suffix="byok",
        secret="sk-tenant",
    )

    await _log(router, request, _response())

    row = _persist(usage_db)[0]
    assert row.extra_metadata == {
        "billed": False,
        "upstream": "tenant",
        "credential_id": 9,
        "key_suffix": "byok",
        "cost_known": True,
    }
    assert float(row.cost) == pytest.approx(
        calculate_cost("openai", "gpt-4o-mini", 100, 20)
    )


@pytest.mark.asyncio
async def test_failed_call_is_marked_calculated_and_skipped_by_backfill(usage_db):
    service = LlmUsageService(db_session=usage_db, db_session_read=usage_db)
    router = _router(service)
    request = _request()

    await _log(
        router,
        request,
        None,
        is_success=False,
        status_code=500,
        error_message="upstream exploded",
    )

    rows = _persist(usage_db)
    assert len(rows) == 1
    row = rows[0]
    assert float(row.cost) == 0.0
    assert row.cost_calculated is True
    assert service.get_pending_cost_calculations() == []

    # The Celery/backfill job remains an idempotent no-op for written rows.
    result = execute_process_uncalculated_costs_job(
        task_id="cost-on-write-test", db_session=usage_db
    )
    assert result == "No rows to update."
    assert float(_persist(usage_db)[0].cost) == 0.0

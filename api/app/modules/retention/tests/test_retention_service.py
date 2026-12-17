from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import config
from app.modules.cache_audit.cache_audit_model import CacheEvaluation
from app.modules.gateway_requests.gateway_requests_model import GatewayRequestLog
from app.modules.llm_usage.llm_usage_model import LlmUsageLog
from app.modules.retention.retention_service import RetentionService
from app.modules.shadow_cache.shadow_cache_model import ShadowCacheEvaluation


def _engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for model in (
        GatewayRequestLog,
        LlmUsageLog,
        ShadowCacheEvaluation,
        CacheEvaluation,
    ):
        model.__table__.create(eng)
    return eng


def _service(engine):
    return RetentionService(session_factory=sessionmaker(bind=engine))


def test_retention_sweep_deletes_only_expired_rows(monkeypatch):
    eng = _engine()
    svc = _service(eng)
    now = datetime.now(UTC)
    old = now - timedelta(days=40)
    recent = now - timedelta(days=1)

    with sessionmaker(bind=eng)() as session:
        session.add(
            GatewayRequestLog(
                tenant_id="t1", created_at=old, query_text="q1", routing_decision="LLM"
            )
        )
        session.add(
            GatewayRequestLog(
                tenant_id="t1",
                created_at=recent,
                query_text="q2",
                routing_decision="LLM",
            )
        )
        session.add(
            LlmUsageLog(
                tenant_id="t1",
                service_name="openai",
                caller_service_name="test",
                model="gpt-4o-mini",
                created_at=old,
                cost=0.0,
                cost_calculated=True,
            )
        )
        session.add(
            LlmUsageLog(
                tenant_id="t1",
                service_name="openai",
                caller_service_name="test",
                model="gpt-4o-mini",
                created_at=recent,
                cost=0.0,
                cost_calculated=True,
            )
        )
        session.commit()

    monkeypatch.setattr(config, "RETENTION_ENABLED", True)
    monkeypatch.setattr(config, "RETENTION_GATEWAY_REQUESTS_DAYS", 30)
    monkeypatch.setattr(config, "RETENTION_LLM_USAGE_DAYS", 30)
    monkeypatch.setattr(config, "RETENTION_SHADOW_CACHE_EVALUATIONS_DAYS", 0)
    monkeypatch.setattr(config, "RETENTION_CACHE_EVALUATIONS_DAYS", 0)
    monkeypatch.setattr(config, "RETENTION_SWEEP_BATCH_SIZE", 10)

    dry = svc.run_retention_sweep(dry_run=True)
    by_table = {r.table: r for r in dry.results}
    assert by_table["gateway_requests"].matched == 1
    assert by_table["gateway_requests"].deleted == 0
    assert by_table["llm_usage_logs"].matched == 1

    real = svc.run_retention_sweep(dry_run=False)
    by_table = {r.table: r for r in real.results}
    assert by_table["gateway_requests"].deleted == 1
    assert by_table["llm_usage_logs"].deleted == 1

    with sessionmaker(bind=eng)() as session:
        assert session.query(GatewayRequestLog).count() == 1
        assert session.query(LlmUsageLog).count() == 1


def test_export_is_tenant_scoped(monkeypatch):
    eng = _engine()
    # create extra tables used by export
    from app.modules.api_keys.api_keys_model import ApiKey
    from app.modules.conversation.conversation_model import Conversation, Message
    from app.modules.llm_quota.llm_quota_model import LlmQuotaRule
    from app.modules.provider_credentials.provider_credentials_model import (
        ProviderCredential,
    )
    from app.modules.tenant_policy.tenant_policy_model import TenantPrivacyPolicy

    for model in (
        ApiKey,
        Conversation,
        Message,
        LlmQuotaRule,
        ProviderCredential,
        TenantPrivacyPolicy,
    ):
        model.__table__.create(eng)
    svc = _service(eng)
    now = datetime.now(UTC)
    with sessionmaker(bind=eng)() as session:
        session.add(
            GatewayRequestLog(
                tenant_id="t1", created_at=now, query_text="q1", routing_decision="LLM"
            )
        )
        session.add(
            GatewayRequestLog(
                tenant_id="t2", created_at=now, query_text="q2", routing_decision="LLM"
            )
        )
        session.commit()

    out = svc.export_tenant_data(tenant_id="t1")
    assert out.counts["gateway_requests"] == 1
    assert [r["query_text"] for r in out.tables["gateway_requests"]] == ["q1"]


def test_erase_tenant_db_dry_run_and_real(monkeypatch):
    eng = _engine()
    from app.modules.api_keys.api_keys_model import ApiKey
    from app.modules.conversation.conversation_model import Conversation, Message
    from app.modules.llm_quota.llm_quota_model import LlmQuotaRule
    from app.modules.provider_credentials.provider_credentials_model import (
        ProviderCredential,
    )
    from app.modules.tenant_policy.tenant_policy_model import TenantPrivacyPolicy

    for model in (
        ApiKey,
        Conversation,
        Message,
        LlmQuotaRule,
        ProviderCredential,
        TenantPrivacyPolicy,
    ):
        model.__table__.create(eng)
    svc = _service(eng)
    now = datetime.now(UTC)
    with sessionmaker(bind=eng)() as session:
        session.add(
            GatewayRequestLog(
                tenant_id="t1", created_at=now, query_text="q1", routing_decision="LLM"
            )
        )
        session.add(
            GatewayRequestLog(
                tenant_id="t2", created_at=now, query_text="q2", routing_decision="LLM"
            )
        )
        session.commit()

    dry = svc.erase_tenant_db(tenant_id="t1", dry_run=True)
    by_name = {r.name: r for r in dry}
    assert by_name["gateway_requests"].matched == 1
    assert by_name["gateway_requests"].deleted == 0
    with sessionmaker(bind=eng)() as session:
        assert session.query(GatewayRequestLog).count() == 2

    real = svc.erase_tenant_db(tenant_id="t1", dry_run=False)
    by_name = {r.name: r for r in real}
    assert by_name["gateway_requests"].deleted == 1
    with sessionmaker(bind=eng)() as session:
        rows = session.query(GatewayRequestLog).all()
        assert len(rows) == 1
        assert rows[0].tenant_id == "t2"

"""Postgres-backed RPM/TPM quota counters used when Redis is unavailable.

Redis remains the fast path: a healthy Redis must never touch the Postgres
counter table. When Redis is disabled (``redis_service.redis is None``), returns
``None``, or raises, the service falls back to ``llm_quota_counters`` and keeps
enforcing the same RPM/TPM limits and headers. If Postgres also fails, quota
counting fails open with an error log rather than a 5xx.
"""

import asyncio
import logging
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text

from app.core.config import config
from app.core.database import SessionLocal
from app.modules.llm_quota.llm_quota_service import (
    QUOTA_WINDOW_SECONDS,
    LlmQuotaService,
)


class _FakeResult:
    def __init__(self, row=None):
        self._row = row

    def mappings(self):
        return self

    def first(self):
        return self._row


class _RecordingSession:
    def __init__(self, rows=None, error=None):
        self.rows = list(rows or [])
        self.error = error
        self.calls = []
        self.commits = 0

    def execute(self, statement, params=None):
        self.calls.append((str(statement), params or {}))
        if self.error is not None:
            raise self.error
        row = self.rows.pop(0) if self.rows else None
        return _FakeResult(row)

    def commit(self):
        self.commits += 1


class DisabledRedis:
    """Explicitly disabled Redis client (the no-REDIS_URL deployment)."""

    redis = None

    def __init__(self):
        self.calls = []

    async def get(self, key):
        self.calls.append(("get", key))
        return None

    async def incr_with_ttl(self, key, ttl):
        self.calls.append(("incr_with_ttl", key, ttl))
        return None

    async def incrby_with_ttl(self, key, amount, ttl):
        self.calls.append(("incrby_with_ttl", key, amount, ttl))
        return None

    async def remaining_ttl(self, key):
        self.calls.append(("remaining_ttl", key))
        return None


class SilentNoneRedis:
    """Client object present, but every call returns None (swallowed failure)."""

    redis = object()

    async def get(self, key):
        return None

    async def incr_with_ttl(self, key, ttl):
        return None

    async def incrby_with_ttl(self, key, amount, ttl):
        return None

    async def remaining_ttl(self, key):
        return None


class RaisingRedis:
    redis = object()

    async def get(self, key):
        raise ConnectionError("redis down")

    async def incr_with_ttl(self, key, ttl):
        raise ConnectionError("redis down")

    async def incrby_with_ttl(self, key, amount, ttl):
        raise ConnectionError("redis down")

    async def remaining_ttl(self, key):
        raise ConnectionError("redis down")


class HealthyRedis:
    """Redis double whose counters behave like the real fast path."""

    def __init__(self, rpm=1, tpm="500", budget=None, ttl=30):
        self.redis = object()
        self.rpm = rpm
        self.tpm = tpm
        self.budget = budget
        self.ttl = ttl
        self.incr_keys = []
        self.incrby_keys = []

    async def get(self, key):
        if key.startswith("budget:"):
            return self.budget
        if key.startswith("rpm:"):
            return "0"
        return self.tpm

    async def incr_with_ttl(self, key, ttl):
        self.incr_keys.append(key)
        return self.rpm

    async def incrby_with_ttl(self, key, amount, ttl):
        self.incrby_keys.append((key, amount, ttl))
        return int(self.tpm or 0) + amount

    async def remaining_ttl(self, key):
        return self.ttl


def _service(redis, session, max_rpm=10, max_tpm=1000):
    service = LlmQuotaService(redis_service=redis, db_session=session)

    async def limits(*args, **kwargs):
        return max_rpm, max_tpm, None

    service.get_applicable_limits = limits  # type: ignore[method-assign]
    return service


def _row(count, reset_seconds):
    return {"count": count, "reset_seconds": reset_seconds}


# --- Check quota enforcement ------------------------------------------------


async def test_check_quota_enforces_rpm_with_redis_disabled():
    redis = DisabledRedis()
    session = _RecordingSession(rows=[_row(11, 42), _row(0, 60)])
    service = _service(redis, session, max_rpm=10, max_tpm=1000)

    with pytest.raises(HTTPException) as excinfo:
        await service.check_quota(
            api_key="sk-tenant", provider="openai", model="gpt-4o"
        )

    exc = excinfo.value
    assert exc.status_code == 429
    assert "Rate limit exceeded (Limit: 10 RPM)" in exc.detail
    assert exc.headers["X-RateLimit-Limit-Requests"] == "10"
    assert exc.headers["X-RateLimit-Remaining-Requests"] == "0"
    assert exc.headers["X-RateLimit-Reset-Requests"] == "42"
    assert exc.headers["X-RateLimit-Limit-Tokens"] == "1000"
    assert exc.headers["X-RateLimit-Remaining-Tokens"] == "1000"
    assert exc.headers["X-RateLimit-Reset-Tokens"] == "60"
    assert exc.headers["X-EchoGate-Quota-Reason"] == "rpm"
    assert exc.headers["Retry-After"] == "42"

    # The disabled Redis client was never called.
    assert redis.calls == []

    upsert_sql, upsert_params = session.calls[0]
    assert "INSERT INTO llm_quota_counters" in upsert_sql
    assert "ON CONFLICT (counter_key) DO UPDATE SET" in upsert_sql
    assert "RETURNING" in upsert_sql
    assert upsert_params["counter_key"] == "rpm:sk-tenant:openai:gpt-4o:any"
    assert upsert_params["amount"] == 1
    assert upsert_params["window_seconds"] == QUOTA_WINDOW_SECONDS
    assert "SELECT" in session.calls[1][0]
    assert session.commits == 1


async def test_check_quota_enforces_tpm_with_redis_disabled():
    session = _RecordingSession(rows=[_row(1, 60), _row(1500, 42)])
    service = _service(DisabledRedis(), session, max_rpm=10, max_tpm=1000)

    with pytest.raises(HTTPException) as excinfo:
        await service.check_quota(
            api_key="sk-tenant", provider="openai", model="gpt-4o"
        )

    exc = excinfo.value
    assert exc.status_code == 429
    assert "Token rate limit exceeded (Limit: 1000 TPM)" in exc.detail
    assert exc.headers["X-RateLimit-Remaining-Requests"] == "9"
    assert exc.headers["X-RateLimit-Reset-Requests"] == "60"
    assert exc.headers["X-RateLimit-Remaining-Tokens"] == "0"
    assert exc.headers["X-RateLimit-Reset-Tokens"] == "42"
    assert exc.headers["X-EchoGate-Quota-Reason"] == "tpm"
    assert exc.headers["Retry-After"] == "42"


async def test_check_quota_reports_accurate_remaining_under_postgres_fallback():
    session = _RecordingSession(rows=[_row(4, 30), _row(500, 20)])
    service = _service(DisabledRedis(), session, max_rpm=10, max_tpm=1000)

    status = await service.check_quota(
        api_key="sk-tenant", provider="openai", model="gpt-4o"
    )

    assert status.remaining_requests == 6
    assert status.remaining_tokens == 500
    assert status.reset_requests_seconds == 30
    assert status.reset_tokens_seconds == 20
    assert session.commits == 1


@pytest.mark.parametrize("redis_factory", [SilentNoneRedis, RaisingRedis])
async def test_check_quota_falls_back_when_redis_calls_return_none_or_raise(
    redis_factory,
):
    session = _RecordingSession(rows=[_row(1, 45), _row(0, 45)])
    service = _service(redis_factory(), session, max_rpm=10, max_tpm=1000)

    status = await service.check_quota(
        api_key="sk-tenant", provider="openai", model="gpt-4o"
    )

    assert status.remaining_requests == 9
    assert status.reset_requests_seconds == 45
    assert len(session.calls) == 2
    assert session.commits == 1


async def test_check_quota_fails_open_and_logs_when_postgres_also_fails(caplog):
    session = _RecordingSession(error=RuntimeError("postgres down"))
    service = _service(DisabledRedis(), session, max_rpm=10, max_tpm=1000)

    with caplog.at_level(logging.ERROR):
        status = await service.check_quota(
            api_key="sk-tenant", provider="openai", model="gpt-4o"
        )

    assert status.remaining_requests == 10
    assert status.remaining_tokens == 1000
    assert status.reset_requests_seconds == QUOTA_WINDOW_SECONDS
    assert status.reset_tokens_seconds == QUOTA_WINDOW_SECONDS
    assert "Postgres quota fallback failed in check_quota" in caplog.text


# --- record_tokens ----------------------------------------------------------


async def test_record_tokens_falls_back_to_postgres():
    session = _RecordingSession(rows=[_row(150, 60)])
    service = _service(DisabledRedis(), session)

    await service.record_tokens(
        "sk-tenant", 150, provider="openai", model="gpt-4o-mini", user_id="u1"
    )

    assert len(session.calls) == 1
    sql, params = session.calls[0]
    assert "INSERT INTO llm_quota_counters" in sql
    assert "ON CONFLICT (counter_key) DO UPDATE SET" in sql
    assert params["counter_key"] == "tpm:sk-tenant:openai:gpt-4o-mini:u1"
    assert params["amount"] == 150
    assert session.commits == 1


@pytest.mark.parametrize("redis_factory", [SilentNoneRedis, RaisingRedis])
async def test_record_tokens_falls_back_when_redis_returns_none_or_raises(
    redis_factory,
):
    session = _RecordingSession(rows=[_row(75, 60)])
    service = _service(redis_factory(), session)

    await service.record_tokens("sk-tenant", 75, provider="openai", model="gpt-4o")

    assert len(session.calls) == 1
    assert session.calls[0][1]["amount"] == 75
    assert session.commits == 1


async def test_record_tokens_fails_open_and_logs_when_postgres_also_fails(caplog):
    session = _RecordingSession(error=RuntimeError("postgres down"))
    service = _service(DisabledRedis(), session)

    with caplog.at_level(logging.ERROR):
        await service.record_tokens("sk-tenant", 75, provider="openai", model="gpt-4o")

    assert "Postgres quota fallback failed in record_tokens" in caplog.text


# --- peek_quota -------------------------------------------------------------


async def test_peek_quota_uses_postgres_fallback():
    session = _RecordingSession(rows=[_row(3, 42), _row(1234, 30)])
    service = _service(DisabledRedis(), session, max_rpm=8, max_tpm=5000)

    snapshot = await service.peek_quota(
        api_key="sk-tenant", provider="openai", model="gpt-4o"
    )

    assert snapshot.available is True
    assert snapshot.uses_defaults is False
    assert snapshot.status.remaining_requests == 5
    assert snapshot.status.remaining_tokens == 3766
    assert snapshot.status.reset_requests_seconds == 42
    assert snapshot.status.reset_tokens_seconds == 30
    assert len(session.calls) == 2
    assert all("SELECT" in sql for sql, _ in session.calls)
    assert session.commits == 0


async def test_peek_quota_falls_back_when_redis_returns_none():
    session = _RecordingSession(rows=[_row(2, 40), _row(0, 40)])
    service = _service(SilentNoneRedis(), session, max_rpm=8, max_tpm=5000)

    snapshot = await service.peek_quota(
        api_key="sk-tenant", provider="openai", model="gpt-4o"
    )

    assert snapshot.available is True
    assert snapshot.status.remaining_requests == 6
    assert len(session.calls) == 2


async def test_peek_quota_fails_open_and_logs_when_postgres_also_fails(caplog):
    session = _RecordingSession(error=RuntimeError("postgres down"))
    service = _service(DisabledRedis(), session, max_rpm=8, max_tpm=5000)

    with caplog.at_level(logging.ERROR):
        snapshot = await service.peek_quota(
            api_key="sk-tenant", provider="openai", model="gpt-4o"
        )

    assert snapshot.available is False
    assert snapshot.status.remaining_requests == 8
    assert snapshot.status.remaining_tokens == 5000
    assert "Postgres quota fallback failed in peek_quota" in caplog.text


# --- Redis fast path --------------------------------------------------------


async def test_healthy_redis_never_touches_postgres_counters():
    redis = HealthyRedis(rpm=1, tpm="500", ttl=30)
    session = _RecordingSession(error=AssertionError("Postgres must not be used"))
    service = _service(redis, session, max_rpm=10, max_tpm=20000)

    status = await service.check_quota(
        api_key="sk-tenant", provider="openai", model="gpt-4o"
    )
    snapshot = await service.peek_quota(
        api_key="sk-tenant", provider="openai", model="gpt-4o"
    )
    await service.record_tokens("sk-tenant", 100, provider="openai", model="gpt-4o")

    assert status.remaining_requests == 9
    assert snapshot.available is True
    assert session.calls == []
    assert session.commits == 0
    assert redis.incr_keys == ["rpm:sk-tenant:openai:gpt-4o:any"]
    assert redis.incrby_keys == [("tpm:sk-tenant:openai:gpt-4o:any", 100, 60)]


# --- Real Postgres integration (skipped when unavailable) -------------------


def _database_ready() -> bool:
    try:
        probe = create_engine(config.DATABASE_URL, connect_args={"connect_timeout": 2})
        with probe.connect() as connection:
            exists = connection.execute(
                text("SELECT to_regclass('public.llm_quota_counters') IS NOT NULL")
            ).scalar()
        probe.dispose()
        return bool(exists)
    except Exception:
        return False


requires_db = pytest.mark.skipif(
    not _database_ready(),
    reason="Postgres with the llm_quota_counters migration is not reachable",
)


def _cleanup_counter_bucket(bucket: str) -> None:
    with SessionLocal() as session:
        session.execute(
            text("DELETE FROM llm_quota_counters WHERE counter_key LIKE :pattern"),
            {"pattern": f"%{bucket}%"},
        )
        session.commit()


def _db_service(max_rpm: int, max_tpm: int = 1_000_000) -> LlmQuotaService:
    service = LlmQuotaService(
        redis_service=DisabledRedis(), session_factory=SessionLocal
    )

    async def limits(*args, **kwargs):
        return max_rpm, max_tpm, None

    service.get_applicable_limits = limits  # type: ignore[method-assign]
    return service


@requires_db
async def test_postgres_counter_increment_is_atomic_under_concurrency():
    bucket = f"itest_quota_{uuid.uuid4().hex}"
    service = _db_service(max_rpm=10)
    try:
        results = await asyncio.gather(
            *[
                service.check_quota(api_key=bucket, provider="openai", model="gpt-4o")
                for _ in range(40)
            ],
            return_exceptions=True,
        )

        ok = [r for r in results if not isinstance(r, BaseException)]
        refused = [r for r in results if isinstance(r, HTTPException)]
        assert len(ok) == 10
        assert len(refused) == 30
        assert all(r.status_code == 429 for r in refused)
        assert sorted(r.remaining_requests for r in ok) == list(range(10))

        with SessionLocal() as session:
            total = session.execute(
                text("SELECT count FROM llm_quota_counters WHERE counter_key = :key"),
                {"key": f"rpm:{bucket}:openai:gpt-4o:any"},
            ).scalar_one()
        assert total == 40
    finally:
        _cleanup_counter_bucket(bucket)


@requires_db
async def test_postgres_token_increment_is_atomic_under_concurrency():
    bucket = f"itest_quota_{uuid.uuid4().hex}"
    service = _db_service(max_rpm=100)
    try:
        await asyncio.gather(
            *[
                service.record_tokens(bucket, 100, provider="openai", model="gpt-4o")
                for _ in range(20)
            ]
        )

        with SessionLocal() as session:
            total = session.execute(
                text("SELECT count FROM llm_quota_counters WHERE counter_key = :key"),
                {"key": f"tpm:{bucket}:openai:gpt-4o:any"},
            ).scalar_one()
        assert total == 2000
    finally:
        _cleanup_counter_bucket(bucket)


@requires_db
async def test_postgres_fallback_resets_an_expired_window():
    bucket = f"itest_quota_{uuid.uuid4().hex}"
    counter_key = f"rpm:{bucket}:openai:gpt-4o:any"
    with SessionLocal() as session:
        session.execute(
            text(
                "INSERT INTO llm_quota_counters "
                "(counter_key, window_start, expires_at, count, updated_at) "
                "VALUES (:key, now() - INTERVAL '2 minutes', "
                "now() - INTERVAL '1 minute', 99, now())"
            ),
            {"key": counter_key},
        )
        session.commit()

    service = _db_service(max_rpm=2)
    try:
        status = await service.check_quota(
            api_key=bucket, provider="openai", model="gpt-4o"
        )

        assert status.remaining_requests == 1
        assert status.reset_requests_seconds > 0
        with SessionLocal() as session:
            total = session.execute(
                text("SELECT count FROM llm_quota_counters WHERE counter_key = :key"),
                {"key": counter_key},
            ).scalar_one()
        assert total == 1
    finally:
        _cleanup_counter_bucket(bucket)


@requires_db
def test_llm_quota_counters_has_rls_enabled_forced_and_permissive_policy():
    with SessionLocal() as session:
        rls_flags = session.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relname = 'llm_quota_counters'"
            )
        ).one()
        policies = set(
            session.execute(
                text(
                    "SELECT tablename, policyname FROM pg_policies "
                    "WHERE tablename = 'llm_quota_counters'"
                )
            ).all()
        )
        privileges = [
            session.execute(
                text("SELECT has_table_privilege('llm_quota_counters', :privilege)"),
                {"privilege": privilege},
            ).scalar()
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
        ]

    assert tuple(rls_flags) == (True, True)
    assert (
        "llm_quota_counters",
        "llm_quota_counters_app_policy",
    ) in policies
    assert all(privileges)

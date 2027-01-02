"""Postgres-backed idempotency store used when Redis is absent.

The in-memory fake session interprets the exact SQL statements issued by
``app.core.idempotency`` so the fallback flow (claim -> complete -> peek,
conflict, in-progress, expiry re-claim) is exercised hermetically. Real
Postgres RLS/atomicity checks are skipped when no migrated database is
reachable, matching the llm_quota Postgres fallback tests.
"""

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import create_engine, text
from starlette.testclient import TestClient

from app.core import idempotency
from app.core.config import config
from app.core.database import SessionLocal
from app.core.dependencies import (
    get_llm_quota_service,
    get_llm_router_service,
    get_redis_service,
)
from app.core.idempotency import IdempotencyMiddleware
from app.core.middlewares import TenantContextMiddleware, UserMiddleware
from app.modules.chat.chat_controller import api_v1_router
from app.modules.chat.chat_schema import (
    ChatCompletionResponse,
    ChatMessage,
    Choice,
    Usage,
)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class _FakeResult:
    def __init__(self, row=None):
        self._row = row

    def mappings(self):
        return self

    def first(self):
        return self._row


class _FakeIdempotencySession:
    """Stateful double for the ``idempotency_keys`` statements."""

    def __init__(self, store=None, error=None):
        self.store = store if store is not None else {}
        self.error = error
        self.calls = []
        self.commits = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def commit(self):
        self.commits += 1

    def rollback(self):
        return None

    def close(self):
        return None

    def execute(self, statement, params=None):
        sql = str(statement)
        params = params or {}
        self.calls.append((sql, params))
        if self.error is not None:
            raise self.error

        now = datetime.now(UTC)
        key = (params.get("owner_hash"), params.get("key_hash"))

        if "INSERT INTO idempotency_keys" in sql:
            existing = self.store.get(key)
            if existing is not None and existing["expires_at"] > now:
                return _FakeResult(None)
            row = {
                "owner_hash": params["owner_hash"],
                "key_hash": params["key_hash"],
                "request_hash": params["request_hash"],
                "state": idempotency.STATE_IN_PROGRESS,
                "status_code": None,
                "body": None,
                "expires_at": now
                + timedelta(seconds=int(params.get("ttl_seconds", 0))),
            }
            self.store[key] = row
            return _FakeResult({"owner_hash": params["owner_hash"]})

        if "UPDATE idempotency_keys" in sql:
            row = self.store.get(key)
            if row is not None:
                body = params.get("body")
                if isinstance(body, str):
                    body = json.loads(body)
                row.update(
                    {
                        "request_hash": params["request_hash"],
                        "state": idempotency.STATE_COMPLETED,
                        "status_code": params["status_code"],
                        "body": body,
                        "expires_at": now
                        + timedelta(seconds=int(params.get("ttl_seconds", 0))),
                    }
                )
            return _FakeResult(None)

        if "DELETE FROM idempotency_keys" in sql:
            row = self.store.get(key)
            if (
                row is not None
                and row["state"] == idempotency.STATE_IN_PROGRESS
                and row["request_hash"] == params["request_hash"]
            ):
                del self.store[key]
            return _FakeResult(None)

        if "SELECT state, request_hash, status_code, body" in sql:
            row = self.store.get(key)
            if row is None or row["expires_at"] <= now:
                return _FakeResult(None)
            return _FakeResult(
                {
                    "state": row["state"],
                    "request_hash": row["request_hash"],
                    "status_code": row["status_code"],
                    "body": row["body"],
                }
            )

        raise AssertionError(f"Unexpected SQL in fake session: {sql}")


class _FakeSessionFactory:
    def __init__(self, session):
        self.session = session
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.session


class _ErrorFactory:
    def __init__(self, error=None):
        self.error = error or RuntimeError("postgres down")
        self.calls = 0

    def __call__(self):
        self.calls += 1
        raise self.error


class _NoRedis:
    redis = None


class FakeRedis:
    def __init__(self):
        self.store = {}

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def get(self, key):
        return self.store.get(key)

    async def delete(self, key):
        return 1 if self.store.pop(key, None) is not None else 0


class _FakeRedisService:
    def __init__(self):
        self.redis = FakeRedis()


def _factory(error=None):
    session = _FakeIdempotencySession(error=error)
    return session, _FakeSessionFactory(session)


def _seed_row(
    session,
    *,
    owner,
    idempotency_key,
    request_hash,
    state,
    status_code=None,
    body=None,
    expires_delta,
):
    session.store[(_sha(owner), _sha(idempotency_key))] = {
        "owner_hash": _sha(owner),
        "key_hash": _sha(idempotency_key),
        "request_hash": request_hash,
        "state": state,
        "status_code": status_code,
        "body": body,
        "expires_at": datetime.now(UTC) + expires_delta,
    }


@pytest.fixture(autouse=True)
def _deterministic_ttls(monkeypatch):
    monkeypatch.setattr(config, "IDEMPOTENCY_ENABLED", True)
    monkeypatch.setattr(config, "IDEMPOTENCY_TTL_SECONDS", 3600)
    monkeypatch.setattr(config, "IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS", 60)


@pytest.mark.parametrize("redis_service", [None, _NoRedis()])
async def test_claim_complete_peek_replays_from_postgres(redis_service):
    _session, factory = _factory()

    assert (
        await idempotency.peek_idempotent_request(
            redis_service,
            owner="tenant-a",
            idempotency_key="key-1",
            request_hash="hash-1",
            session_factory=factory,
        )
        is None
    )
    assert (
        await idempotency.claim_idempotent_request(
            redis_service,
            owner="tenant-a",
            idempotency_key="key-1",
            request_hash="hash-1",
            session_factory=factory,
        )
        is True
    )
    in_progress = await idempotency.peek_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-1",
        request_hash="hash-1",
        session_factory=factory,
    )
    assert in_progress is not None
    assert in_progress.state == idempotency.STATE_IN_PROGRESS

    await idempotency.complete_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-1",
        request_hash="hash-1",
        status_code=201,
        body={"id": "resp-1"},
        session_factory=factory,
    )

    replay = await idempotency.peek_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-1",
        request_hash="hash-1",
        session_factory=factory,
    )
    assert replay is not None
    assert replay.state == idempotency.STATE_COMPLETED
    assert replay.status_code == 201
    assert replay.body == {"id": "resp-1"}


@pytest.mark.parametrize("redis_service", [None, _NoRedis()])
async def test_same_key_different_body_conflicts_in_postgres(redis_service):
    _session, factory = _factory()
    assert await idempotency.claim_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-2",
        request_hash="hash-1",
        session_factory=factory,
    )
    await idempotency.complete_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-2",
        request_hash="hash-1",
        status_code=200,
        body={"id": "resp-2"},
        session_factory=factory,
    )

    with pytest.raises(HTTPException) as excinfo:
        await idempotency.peek_idempotent_request(
            redis_service,
            owner="tenant-a",
            idempotency_key="key-2",
            request_hash="hash-other",
            session_factory=factory,
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["error_code"] == "idempotency_key_conflict"

    with pytest.raises(HTTPException) as excinfo:
        await idempotency.begin_idempotent_request(
            redis_service,
            owner="tenant-a",
            idempotency_key="key-2",
            request_hash="hash-other",
            session_factory=factory,
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["error_code"] == "idempotency_key_conflict"


@pytest.mark.parametrize("redis_service", [None, _NoRedis()])
async def test_duplicate_in_progress_conflicts_in_postgres(redis_service):
    _session, factory = _factory()
    assert (
        await idempotency.begin_idempotent_request(
            redis_service,
            owner="tenant-a",
            idempotency_key="key-3",
            request_hash="hash-1",
            session_factory=factory,
        )
        is None
    )

    with pytest.raises(HTTPException) as excinfo:
        await idempotency.begin_idempotent_request(
            redis_service,
            owner="tenant-a",
            idempotency_key="key-3",
            request_hash="hash-1",
            session_factory=factory,
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail["error_code"] == "idempotency_key_in_progress"


async def test_expired_row_is_ignored_and_reclaimed_atomically():
    session, factory = _factory()
    _seed_row(
        session,
        owner="tenant-a",
        idempotency_key="key-4",
        request_hash="hash-old",
        state=idempotency.STATE_COMPLETED,
        status_code=200,
        body={"id": "stale"},
        expires_delta=timedelta(seconds=-1),
    )

    # Expired row is ignored on lookup (no conflict against a new body).
    assert (
        await idempotency.peek_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-4",
            request_hash="hash-new",
            session_factory=factory,
        )
        is None
    )

    # The claim upsert re-claims the expired row atomically.
    assert (
        await idempotency.claim_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-4",
            request_hash="hash-new",
            session_factory=factory,
        )
        is True
    )
    await idempotency.complete_idempotent_request(
        None,
        owner="tenant-a",
        idempotency_key="key-4",
        request_hash="hash-new",
        status_code=200,
        body={"id": "fresh"},
        session_factory=factory,
    )
    replay = await idempotency.peek_idempotent_request(
        None,
        owner="tenant-a",
        idempotency_key="key-4",
        request_hash="hash-new",
        session_factory=factory,
    )
    assert replay is not None
    assert replay.body == {"id": "fresh"}

    claim_sql, _params = session.calls[
        next(
            i
            for i, (sql, _p) in enumerate(session.calls)
            if "INSERT INTO idempotency_keys" in sql
        )
    ]
    assert "WHERE idempotency_keys.expires_at <= now()" in claim_sql


async def test_live_row_cannot_be_reclaimed():
    _session, factory = _factory()
    assert await idempotency.claim_idempotent_request(
        None,
        owner="tenant-a",
        idempotency_key="key-5",
        request_hash="hash-1",
        session_factory=factory,
    )
    assert (
        await idempotency.claim_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-5",
            request_hash="hash-1",
            session_factory=factory,
        )
        is False
    )


async def test_clear_in_progress_allows_retry():
    _session, factory = _factory()
    assert await idempotency.claim_idempotent_request(
        None,
        owner="tenant-a",
        idempotency_key="key-6",
        request_hash="hash-1",
        session_factory=factory,
    )
    await idempotency.clear_in_progress_idempotent_request(
        None,
        owner="tenant-a",
        idempotency_key="key-6",
        request_hash="hash-1",
        session_factory=factory,
    )
    assert (
        await idempotency.claim_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-6",
            request_hash="hash-1",
            session_factory=factory,
        )
        is True
    )


@pytest.mark.parametrize("failure_target", ["execute", "factory"])
async def test_postgres_failure_logs_warning_and_fails_open(caplog, failure_target):
    if failure_target == "execute":
        _session, factory = _factory(error=RuntimeError("postgres down"))
    else:
        factory = _ErrorFactory()

    with caplog.at_level(logging.WARNING, logger="app.core.idempotency"):
        assert (
            await idempotency.peek_idempotent_request(
                None,
                owner="tenant-a",
                idempotency_key="key-7",
                request_hash="hash-1",
                session_factory=factory,
            )
            is None
        )
        assert (
            await idempotency.claim_idempotent_request(
                None,
                owner="tenant-a",
                idempotency_key="key-7",
                request_hash="hash-1",
                session_factory=factory,
            )
            is False
        )
        await idempotency.complete_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-7",
            request_hash="hash-1",
            status_code=200,
            body={"id": "x"},
            session_factory=factory,
        )
        await idempotency.clear_in_progress_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-7",
            request_hash="hash-1",
            session_factory=factory,
        )
        begin_result = await idempotency.begin_idempotent_request(
            None,
            owner="tenant-a",
            idempotency_key="key-7",
            request_hash="hash-1",
            session_factory=factory,
        )

    assert begin_result is None
    assert "Idempotency Postgres read failed (fail-open)" in caplog.text
    assert "Idempotency Postgres claim failed (fail-open)" in caplog.text
    assert "Idempotency Postgres store failed (ignored)" in caplog.text
    assert "Idempotency Postgres clear failed (ignored)" in caplog.text


async def test_redis_fast_path_never_touches_postgres():
    redis_service = _FakeRedisService()
    session, factory = _factory(error=AssertionError("Postgres must not be used"))

    assert await idempotency.claim_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-8",
        request_hash="hash-1",
        session_factory=factory,
    )
    await idempotency.complete_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-8",
        request_hash="hash-1",
        status_code=200,
        body={"id": "resp-8"},
        session_factory=factory,
    )
    replay = await idempotency.peek_idempotent_request(
        redis_service,
        owner="tenant-a",
        idempotency_key="key-8",
        request_hash="hash-1",
        session_factory=factory,
    )

    assert replay is not None
    assert replay.body == {"id": "resp-8"}
    assert factory.calls == 0
    assert session.calls == []


# --- Middleware integration (no-Redis Postgres path) ------------------------


def _chat_response():
    return ChatCompletionResponse(
        id="chatcmpl-pg",
        created=1,
        model="gpt-4o-mini",
        choices=[
            Choice(
                index=0,
                message=ChatMessage(role="assistant", content="ok"),
                finish_reason="stop",
            )
        ],
        usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
    )


def _middleware_app(redis_service, session_factory):
    from unittest.mock import AsyncMock, MagicMock

    app = FastAPI()
    app.add_middleware(UserMiddleware)
    app.add_middleware(IdempotencyMiddleware)
    app.add_middleware(TenantContextMiddleware)
    app.include_router(api_v1_router)
    app.dependency_overrides[get_redis_service] = lambda: redis_service
    quota = MagicMock()
    quota.check_quota = AsyncMock(return_value=None)
    app.dependency_overrides[get_llm_quota_service] = lambda: quota
    router = MagicMock()
    router.generate_completion = AsyncMock(return_value=_chat_response())
    app.dependency_overrides[get_llm_router_service] = lambda: router
    app.state.idempotency_session_factory = session_factory
    return app, router


def test_middleware_replays_from_postgres_when_redis_absent():
    _session, factory = _factory()
    app, router = _middleware_app(None, factory)
    payload = {
        "service_name": "openai",
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": "hi"}],
    }
    headers = {"Idempotency-Key": "pg-k1"}
    with TestClient(app) as client:
        r1 = client.post("/api/v1/chat/completions", json=payload, headers=headers)
        r2 = client.post("/api/v1/chat/completions", json=payload, headers=headers)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert r2.headers.get("x-echogate-idempotency-replay") == "true"
    assert router.generate_completion.await_count == 1


def test_middleware_conflict_from_postgres_when_redis_absent():
    _session, factory = _factory()
    app, _router = _middleware_app(None, factory)
    headers = {"Idempotency-Key": "pg-k2"}
    with TestClient(app) as client:
        r1 = client.post(
            "/api/v1/chat/completions",
            json={
                "service_name": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "a"}],
            },
            headers=headers,
        )
        r2 = client.post(
            "/api/v1/chat/completions",
            json={
                "service_name": "openai",
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "b"}],
            },
            headers=headers,
        )

    assert r1.status_code == 200
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "idempotency_key_conflict"


def test_middleware_fails_open_when_postgres_unavailable():
    app, router = _middleware_app(None, _ErrorFactory())
    payload = {
        "service_name": "openai",
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": "hi"}],
    }
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/chat/completions",
            json=payload,
            headers={"Idempotency-Key": "pg-k3"},
        )

    assert response.status_code == 200
    assert router.generate_completion.await_count == 1


# --- Real Postgres integration (skipped when unavailable) -------------------


def _database_ready() -> bool:
    try:
        probe = create_engine(config.DATABASE_URL, connect_args={"connect_timeout": 2})
        with probe.connect() as connection:
            exists = connection.execute(
                text("SELECT to_regclass('public.idempotency_keys') IS NOT NULL")
            ).scalar()
        probe.dispose()
        return bool(exists)
    except Exception:
        return False


requires_db = pytest.mark.skipif(
    not _database_ready(),
    reason="Postgres with the idempotency_keys migration is not reachable",
)


def _cleanup(owner: str, key: str) -> None:
    with SessionLocal() as session:
        session.execute(
            text(
                "DELETE FROM idempotency_keys "
                "WHERE owner_hash = :owner_hash AND key_hash = :key_hash"
            ),
            {"owner_hash": _sha(owner), "key_hash": _sha(key)},
        )
        session.commit()


@requires_db
async def test_postgres_store_round_trip_and_expired_reclaim():
    owner = f"itest_owner_{uuid.uuid4().hex}"
    key = "itest-key"
    try:
        service = None
        assert (
            await idempotency.claim_idempotent_request(
                service,
                owner=owner,
                idempotency_key=key,
                request_hash="h1",
                session_factory=SessionLocal,
            )
            is True
        )
        await idempotency.complete_idempotent_request(
            service,
            owner=owner,
            idempotency_key=key,
            request_hash="h1",
            status_code=200,
            body={"id": "resp"},
            session_factory=SessionLocal,
        )
        replay = await idempotency.peek_idempotent_request(
            service,
            owner=owner,
            idempotency_key=key,
            request_hash="h1",
            session_factory=SessionLocal,
        )
        assert replay is not None
        assert replay.body == {"id": "resp"}

        with SessionLocal() as session:
            session.execute(
                text(
                    "UPDATE idempotency_keys SET expires_at = now() - INTERVAL '1 minute' "
                    "WHERE owner_hash = :owner_hash AND key_hash = :key_hash"
                ),
                {"owner_hash": _sha(owner), "key_hash": _sha(key)},
            )
            session.commit()

        assert (
            await idempotency.peek_idempotent_request(
                service,
                owner=owner,
                idempotency_key=key,
                request_hash="h2",
                session_factory=SessionLocal,
            )
            is None
        )
        assert (
            await idempotency.claim_idempotent_request(
                service,
                owner=owner,
                idempotency_key=key,
                request_hash="h2",
                session_factory=SessionLocal,
            )
            is True
        )
    finally:
        _cleanup(owner, key)


@requires_db
async def test_postgres_claim_is_atomic_under_concurrency():
    owner = f"itest_owner_{uuid.uuid4().hex}"
    key = "itest-concurrent"
    try:
        results = await asyncio.gather(
            *[
                idempotency.claim_idempotent_request(
                    None,
                    owner=owner,
                    idempotency_key=key,
                    request_hash="h1",
                    session_factory=SessionLocal,
                )
                for _ in range(20)
            ]
        )
        assert results.count(True) == 1
        assert results.count(False) == 19
    finally:
        _cleanup(owner, key)


@requires_db
def test_idempotency_keys_has_rls_enabled_forced_and_permissive_policy():
    with SessionLocal() as session:
        rls_flags = session.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relname = 'idempotency_keys'"
            )
        ).one()
        policies = set(
            session.execute(
                text(
                    "SELECT tablename, policyname FROM pg_policies "
                    "WHERE tablename = 'idempotency_keys'"
                )
            ).all()
        )
        privileges = [
            session.execute(
                text("SELECT has_table_privilege('idempotency_keys', :privilege)"),
                {"privilege": privilege},
            ).scalar()
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
        ]

    assert tuple(rls_flags) == (True, True)
    assert ("idempotency_keys", "idempotency_keys_app_policy") in policies
    assert all(privileges)

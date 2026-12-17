import asyncio

import pytest
from fastapi import HTTPException

from app.core import idempotency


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


class FakeRedisService:
    def __init__(self):
        self.redis = FakeRedis()


def test_request_hash_is_stable():
    payload = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
    a = idempotency.build_request_hash(
        payload, endpoint="/api/v1/chat/completions", tenant_id="t1"
    )
    b = idempotency.build_request_hash(
        payload, endpoint="/api/v1/chat/completions", tenant_id="t1"
    )
    c = idempotency.build_request_hash(
        payload, endpoint="/api/v1/chat/completions", tenant_id="t2"
    )
    assert a == b
    assert a != c


def test_idempotency_replay_and_conflict(monkeypatch):
    monkeypatch.setattr(idempotency.config, "IDEMPOTENCY_ENABLED", True)
    monkeypatch.setattr(idempotency.config, "IDEMPOTENCY_TTL_SECONDS", 60)
    monkeypatch.setattr(idempotency.config, "IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS", 30)
    svc = FakeRedisService()

    async def run():
        first = await idempotency.begin_idempotent_request(
            svc, tenant_id="t1", idempotency_key="k1", request_hash="h1"
        )
        assert first is None
        await idempotency.complete_idempotent_request(
            svc,
            tenant_id="t1",
            idempotency_key="k1",
            request_hash="h1",
            status_code=200,
            body={"id": "resp1"},
        )
        replay = await idempotency.begin_idempotent_request(
            svc, tenant_id="t1", idempotency_key="k1", request_hash="h1"
        )
        assert replay is not None
        assert replay.body["id"] == "resp1"

        with pytest.raises(HTTPException) as exc:
            await idempotency.begin_idempotent_request(
                svc, tenant_id="t1", idempotency_key="k1", request_hash="h2"
            )
        assert exc.value.status_code == 409

    asyncio.run(run())


def test_idempotency_in_progress_conflict(monkeypatch):
    monkeypatch.setattr(idempotency.config, "IDEMPOTENCY_ENABLED", True)
    svc = FakeRedisService()

    async def run():
        assert (
            await idempotency.begin_idempotent_request(
                svc, tenant_id="t1", idempotency_key="k2", request_hash="h1"
            )
            is None
        )
        with pytest.raises(HTTPException) as exc:
            await idempotency.begin_idempotent_request(
                svc, tenant_id="t1", idempotency_key="k2", request_hash="h1"
            )
        assert exc.value.status_code == 409
        assert exc.value.detail["error_code"] == "idempotency_key_in_progress"

    asyncio.run(run())


def test_idempotency_fail_open_without_redis(monkeypatch):
    monkeypatch.setattr(idempotency.config, "IDEMPOTENCY_ENABLED", True)

    class NoRedis:
        redis = None

    async def run():
        assert (
            await idempotency.begin_idempotent_request(
                NoRedis(), tenant_id="t1", idempotency_key="k", request_hash="h"
            )
            is None
        )

    asyncio.run(run())

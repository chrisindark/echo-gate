"""Tests for orphaned-organisation cache discovery and cleanup."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.dependencies import get_llm_router_service, get_redis_service
from app.modules.admin.admin_api_keys_service import (
    AdminKeyIdentity,
    admin_api_key_service,
)
from app.modules.organizations.organizations_admin_controller import (
    api_v1_router as organizations_admin_router,
)
from app.modules.organizations.organizations_cache_cleanup_service import (
    OrganizationCacheCleanupService,
)
from app.modules.organizations.organizations_model import Organization
from app.modules.organizations.organizations_schema import (
    OrphanedOrgCacheCleanupResponse,
)
from app.modules.pgvector.llm_cache_pgvector_service import (
    PgVectorCacheCollectionService,
)
from app.modules.qdrant.llm_cache_collection_service import LlmCacheCollectionService


def _factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Organization.__table__.create(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with factory() as session:
        session.add(
            Organization(
                tenant_id="org_live",
                name="Live",
                created_by_user_id="alice",
            )
        )
        session.commit()
    return factory


class FakeVectorCache:
    def __init__(self, tenants=None, *, list_error=None, failed_tenants=None):
        self.tenants = set(tenants or set())
        self.list_error = list_error
        self.failed_tenants = set(failed_tenants or set())
        self.list_prefixes: list[str] = []
        self.purge_calls: list[dict] = []

    def list_tenant_ids(self, *, prefix: str = "org_"):
        self.list_prefixes.append(prefix)
        if self.list_error is not None:
            raise self.list_error
        return set(self.tenants)

    def purge_tenant(
        self, *, tenant_id: str, dry_run: bool = True, batch_size: int = 1000
    ):
        self.purge_calls.append(
            {"tenant_id": tenant_id, "dry_run": dry_run, "batch_size": batch_size}
        )
        if tenant_id in self.failed_tenants:
            raise RuntimeError("vector backend down")
        return {
            "matched": 3,
            "deleted": 0 if dry_run else 3,
            "point_ids": [] if dry_run else ["p1", "p2", "p3"],
            "exact_hashes": [] if dry_run else ["vec-exact"],
        }


class FakeRedis:
    def __init__(self, payloads=None, *, scan_error=None, delete_error_keys=None):
        self.payloads = dict(payloads or {})
        self.scan_error = scan_error
        self.delete_error_keys = set(delete_error_keys or set())
        self.deleted: list[str] = []
        self.matches: list[str] = []

    async def scan_keys(self, *, match: str = "*", count: int = 500):
        self.matches.append(match)
        if self.scan_error is not None:
            raise self.scan_error
        return list(self.payloads)

    async def get(self, key: str):
        return self.payloads.get(key)

    async def delete(self, key: str):
        if key in self.delete_error_keys:
            raise RuntimeError("delete failed")
        self.deleted.append(key)
        self.payloads.pop(key, None)
        return 1


_ORPHAN_REDIS_KEY = "a" * 64
_LIVE_REDIS_KEY = "b" * 64


def _redis_payloads():
    return {
        _ORPHAN_REDIS_KEY: json.dumps(
            {"response": {}, "point_id": "p1", "tenant_id": "org_orphan"}
        ),
        _LIVE_REDIS_KEY: json.dumps(
            {"response": {}, "point_id": "p2", "tenant_id": "org_live"}
        ),
        # Non-cache key (quota counter) must be skipped without reading.
        "rpm:org_orphan:1": "not-json",
    }


@pytest.mark.asyncio
async def test_dry_run_finds_orphans_without_deleting():
    vector = FakeVectorCache({"org_live", "org_orphan"})
    redis = FakeRedis(_redis_payloads())
    service = OrganizationCacheCleanupService(session_factory=_factory())

    result = await service.run(
        dry_run=True, llm_cache_service=vector, redis_service=redis
    )

    assert result.dry_run is True
    assert result.live_organizations == 1
    assert [t.tenant_id for t in result.orphaned_tenants] == ["org_orphan"]
    orphan = result.orphaned_tenants[0]
    assert orphan.qdrant_matched == 3
    assert orphan.qdrant_deleted == 0
    assert orphan.redis_matched == 1
    assert orphan.redis_deleted == 0
    assert orphan.qdrant_error is None
    assert vector.list_prefixes == ["org_"]
    assert vector.purge_calls == [
        {"tenant_id": "org_orphan", "dry_run": True, "batch_size": 1000}
    ]
    assert redis.deleted == []
    assert _LIVE_REDIS_KEY in redis.payloads


@pytest.mark.asyncio
async def test_real_run_purges_only_orphaned_tenant_across_cache_layers():
    vector = FakeVectorCache({"org_live", "org_orphan"})
    redis = FakeRedis(_redis_payloads())
    service = OrganizationCacheCleanupService(session_factory=_factory())

    result = await service.run(
        dry_run=False, llm_cache_service=vector, redis_service=redis
    )

    assert [t.tenant_id for t in result.orphaned_tenants] == ["org_orphan"]
    orphan = result.orphaned_tenants[0]
    assert orphan.qdrant_deleted == 3
    assert orphan.redis_deleted == 2
    assert orphan.redis_errors == 0
    assert set(redis.deleted) == {_ORPHAN_REDIS_KEY, "vec-exact"}
    assert _LIVE_REDIS_KEY in redis.payloads
    assert vector.purge_calls[0]["tenant_id"] == "org_orphan"
    assert vector.purge_calls[0]["dry_run"] is False


@pytest.mark.asyncio
async def test_redis_only_orphan_is_discovered_and_deleted():
    # No vector cache available: Redis metadata alone identifies the orphan.
    redis = FakeRedis(_redis_payloads())
    service = OrganizationCacheCleanupService(session_factory=_factory())

    result = await service.run(
        dry_run=False, llm_cache_service=None, redis_service=redis
    )

    assert result.vector_cache_error == "vector_cache_service_unavailable"
    assert [t.tenant_id for t in result.orphaned_tenants] == ["org_orphan"]
    orphan = result.orphaned_tenants[0]
    assert orphan.redis_deleted == 1
    assert redis.deleted == [_ORPHAN_REDIS_KEY]


@pytest.mark.asyncio
async def test_discovery_errors_are_reported_and_do_not_crash():
    vector = FakeVectorCache(list_error=RuntimeError("qdrant unreachable"))
    redis = FakeRedis(scan_error=RuntimeError("redis unavailable"))
    service = OrganizationCacheCleanupService(session_factory=_factory())

    result = await service.run(
        dry_run=False, llm_cache_service=vector, redis_service=redis
    )

    assert result.orphaned_tenants == []
    assert "qdrant unreachable" in (result.vector_cache_error or "")
    assert "redis unavailable" in (result.redis_scan_error or "")


@pytest.mark.asyncio
async def test_purge_failure_is_reported_per_tenant():
    vector = FakeVectorCache({"org_orphan"}, failed_tenants={"org_orphan"})
    redis = FakeRedis(_redis_payloads(), delete_error_keys={_ORPHAN_REDIS_KEY})
    service = OrganizationCacheCleanupService(session_factory=_factory())

    result = await service.run(
        dry_run=False, llm_cache_service=vector, redis_service=redis
    )

    orphan = result.orphaned_tenants[0]
    assert "vector backend down" in (orphan.qdrant_error or "")
    # The Redis key discovered independently still attempted deletion and
    # reported the error instead of raising.
    assert orphan.redis_errors == 1
    assert orphan.redis_deleted == 0


def test_admin_manual_cleanup_endpoint_requires_scope_and_delegates(monkeypatch):
    import app.modules.organizations.organizations_admin_controller as ctrl

    def _resolve(raw):
        if raw == "ega-cache":
            return AdminKeyIdentity(
                key_id=1, name="cache", scopes=frozenset({"cache:write"})
            )
        if raw == "ega-read":
            return AdminKeyIdentity(
                key_id=2, name="read", scopes=frozenset({"cache:read"})
            )
        return None

    monkeypatch.setattr(admin_api_key_service, "resolve_admin_key", _resolve)
    run = AsyncMock(
        return_value=OrphanedOrgCacheCleanupResponse(
            dry_run=True,
            live_organizations=2,
            orphaned_tenants=[],
        )
    )
    monkeypatch.setattr(
        ctrl,
        "OrganizationCacheCleanupService",
        lambda: SimpleNamespace(run=run),
    )

    app = FastAPI()
    app.include_router(organizations_admin_router)
    vector = FakeVectorCache()
    app.dependency_overrides[get_llm_router_service] = lambda: SimpleNamespace(
        llm_cache_service=vector
    )
    redis = FakeRedis()
    app.dependency_overrides[get_redis_service] = lambda: redis

    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/admin/organizations/orphaned-cache/cleanup"
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/admin/organizations/orphaned-cache/cleanup",
                headers={"X-Admin-Key": "ega-read"},
            ).status_code
            == 403
        )
        response = client.post(
            "/api/v1/admin/organizations/orphaned-cache/cleanup",
            headers={"X-Admin-Key": "ega-cache"},
        )
        assert response.status_code == 200
        assert response.json()["response"]["live_organizations"] == 2

    run.assert_awaited_once_with(
        dry_run=True, llm_cache_service=vector, redis_service=redis
    )

    run.reset_mock()
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/admin/organizations/orphaned-cache/cleanup",
            headers={"X-Admin-Key": "ega-cache"},
            json={"dry_run": False},
        )
    assert response.status_code == 200
    run.assert_awaited_once_with(
        dry_run=False, llm_cache_service=vector, redis_service=redis
    )


def test_celery_beat_registers_orphaned_org_cache_cleanup(monkeypatch):
    import app.modules.organizations.tasks as tasks
    from app.worker.celery_app import beat_schedule

    entry = beat_schedule["cleanup-orphaned-organization-cache-every-6-hours"]
    assert entry["task"] == "cleanup_orphaned_organization_cache"
    assert entry["schedule"] == 21600.0

    monkeypatch.setattr(
        tasks.DependencyContainer,
        "get_llm_cache_collection_service",
        classmethod(lambda cls: FakeVectorCache()),
    )

    async def _fake_redis(cls, ping=True):
        return FakeRedis()

    monkeypatch.setattr(
        tasks.DependencyContainer,
        "get_redis_service",
        classmethod(_fake_redis),
    )
    run = AsyncMock(
        return_value=OrphanedOrgCacheCleanupResponse(
            dry_run=False, live_organizations=1, orphaned_tenants=[]
        )
    )
    monkeypatch.setattr(
        tasks,
        "OrganizationCacheCleanupService",
        lambda: SimpleNamespace(run=run),
    )

    result = tasks.execute_cleanup_orphaned_organization_cache_job(dry_run=False)
    assert result["dry_run"] is False
    run.assert_awaited_once()


def test_qdrant_list_tenant_ids_paginates_and_filters_prefix():
    class _Record:
        def __init__(self, payload):
            self.payload = payload

    class _Client:
        def __init__(self):
            self.calls = []

        def collection_exists(self, name):
            return True

        def scroll(self, **kwargs):
            self.calls.append(kwargs)
            if kwargs.get("offset") is None:
                return (
                    [
                        _Record({"tenant_id": "org_a"}),
                        _Record({"tenant_id": "usr_personal"}),
                    ],
                    "next-page",
                )
            return ([_Record({"tenant_id": "org_b"})], None)

    client = _Client()
    service = object.__new__(LlmCacheCollectionService)
    service.client_service = client
    service.collection_name = "cache"

    assert service.list_tenant_ids(prefix="org_") == {"org_a", "org_b"}
    assert [c.get("offset") for c in client.calls] == [None, "next-page"]


def test_pgvector_list_tenant_ids_uses_distinct_query():
    class _Mappings:
        def all(self):
            return [{"tenant_id": "org_a"}, {"tenant_id": "org_b"}]

    class _Result:
        def mappings(self):
            return _Mappings()

    class _Session:
        def __init__(self):
            self.calls = []

        def execute(self, stmt, params=None):
            self.calls.append((str(stmt), dict(params or {})))
            return _Result()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    session = _Session()
    service = object.__new__(PgVectorCacheCollectionService)
    service._session_factory = lambda: session
    service.table_name = "llm_cache_vectors"

    assert service.list_tenant_ids(prefix="org_") == {"org_a", "org_b"}
    sql, params = session.calls[0]
    assert "SELECT DISTINCT tenant_id FROM llm_cache_vectors" in sql
    assert params == {"prefix_len": 4, "prefix": "org_", "max_tenants": 10_000}

"""Unit tests for the pgvector cache backend (ADR 0004 Phase 1).

The Postgres connection is replaced by a scripted fake session that records the
SQL and bound parameters, so these tests pin query/filter shape, result mapping,
validation, eviction behavior, and fail-open handling without a live database.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from app.core.config import config
from app.core.degradation import cache_degradation_scope, is_cache_degraded
from app.modules.pgvector.llm_cache_pgvector_service import (
    PgVectorCacheCollectionService,
)


class FakeMappings:
    def __init__(self, rows):
        self._rows = [dict(row) for row in (rows or [])]

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class FakeResult:
    def __init__(self, rows=None, scalar_value=None, rowcount=0):
        self._rows = rows if rows is not None else []
        self._scalar = scalar_value
        self.rowcount = rowcount

    def mappings(self):
        return FakeMappings(self._rows)

    def scalar(self):
        return self._scalar


class FakeSession:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []
        self.commits = 0
        self.rollbacks = 0

    def execute(self, stmt, params=None):
        sql = getattr(stmt, "text", str(stmt))
        self.calls.append((sql, dict(params or {})))
        if not self.results:
            raise AssertionError(f"Unexpected execute without scripted result: {sql}")
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _row(**overrides):
    row = {
        "id": "point-1",
        "prompt": "hello",
        "system_prompt": None,
        "user_prompt": "hello",
        "response": {"choices": [{"message": {"content": "world"}}]},
        "exact_hash": "hash-1",
        "tenant_id": "tenant-a",
        "user_id": None,
        "session_id": None,
        "conversation_id": None,
        "model": "gpt-4o-mini",
        "service_name": "openai",
        "scope": "TENANT",
        "entities": ["acme"],
        "time_sensitivity": 0.1,
        "intent": "general_query",
        "core_operation": "query",
        "core_subject": "thing",
        "subject_modifier": None,
        "action_modifier": None,
        "embedding_model": "BAAI/bge-small-en-v1.5",
        "embedding_version": "v1",
        "sparse_embedding_version": "sparse-v1",
        "prompt_version": "prompt-v3",
        "intent_prompt_version": "intent-v1",
        "reranker_version": "rerank-v2",
        "cacheable": True,
        "cache_key_version": "key-v1",
        "created_at": 100,
        "expires_at": 200,
        "provider_cost": 0.001,
        "latency_ms": 500,
        "token_count": 100,
        "retention_value": 1.5,
        "hit_count": 2,
        "response_format_hash": None,
        "stop_hash": None,
        "completion_tokens": 10,
        "metadata": {"temperature": 0.0, "prompt_version": "prompt-v3"},
    }
    row.update(overrides)
    return row


class PgVectorServiceTests(unittest.TestCase):
    def _service(self, results=None, vector_size=3):
        self.session = FakeSession(results)
        self.service = PgVectorCacheCollectionService(
            session_factory=lambda: self.session, vector_size=vector_size
        )
        return self.service

    # ------------------------------------------------------------- validation
    def test_rejects_invalid_table_name_and_hnsw_dimension(self):
        with self.assertRaises(ValueError):
            PgVectorCacheCollectionService(table_name="bad; drop table")
        with self.assertRaises(ValueError):
            PgVectorCacheCollectionService(vector_size=2001)
        with self.assertRaises(ValueError):
            PgVectorCacheCollectionService(vector_size=0)

    # ---------------------------------------------------------------- exact
    def test_search_exact_returns_payload_and_id(self):
        service = self._service([FakeResult(rows=[_row()])])
        payload, point_id = service.search_exact("hash-1", tenant_id="tenant-a")

        self.assertEqual(point_id, "point-1")
        self.assertEqual(payload["prompt"], "hello")
        self.assertEqual(payload["entities"], ["acme"])
        self.assertEqual(payload["prompt_version"], "prompt-v3")
        self.assertEqual(payload["temperature"], 0.0)
        self.assertNotIn("id", payload)

        sql, params = self.session.calls[0]
        self.assertIn("exact_hash = :exact_hash", sql)
        self.assertIn("cacheable IS TRUE", sql)
        self.assertIn("tenant_id = :tenant_id", sql)
        self.assertEqual(params["tenant_id"], "tenant-a")

    def test_search_exact_failure_is_fail_open_and_marked_degraded(self):
        service = self._service([RuntimeError("pgvector down")])
        with cache_degradation_scope():
            payload, point_id = service.search_exact("hash-1")
            self.assertIsNone(payload)
            self.assertIsNone(point_id)
            self.assertTrue(is_cache_degraded())

    def test_search_by_exact_hash_applies_extra_filters(self):
        service = self._service([FakeResult(rows=[_row()])])
        hits = service.search_by_exact_hash(
            "hash-1", filter_payload={"tenant_id": "tenant-a"}, limit=5
        )

        self.assertEqual(len(hits), 1)
        self.assertIsNone(hits[0]["score"])
        sql, params = self.session.calls[0]
        self.assertIn("exact_hash = :p0", sql)
        self.assertIn("tenant_id = :p1", sql)
        self.assertEqual(params["p0"], "hash-1")
        self.assertEqual(params["p1"], "tenant-a")
        self.assertEqual(params["limit"], 5)

    # ---------------------------------------------------------------- dense
    def test_query_points_dense_maps_similarity_and_filter(self):
        service = self._service([FakeResult(rows=[{**_row(), "score": 0.93}])])
        matches = service.query_points_dense(
            vector=[0.1, 0.2, 0.3],
            using="user_prompt_embedding",
            filter_payload={"model": "gpt-4o-mini"},
            score_threshold=0.5,
            limit=4,
        )

        self.assertEqual(matches[0]["id"], "point-1")
        self.assertAlmostEqual(matches[0]["score"], 0.93)
        sql, params = self.session.calls[0]
        self.assertIn("user_prompt_embedding <=> CAST(:q AS vector)", sql)
        self.assertIn("model = :p", sql)
        self.assertIn("score_threshold", params)
        self.assertEqual(params["score_threshold"], 0.5)
        self.assertEqual(params["limit"], 4)
        self.assertTrue(params["q"].startswith("[0.1,0.2,0.3"))

    def test_query_points_dense_rejects_unknown_vector_column(self):
        service = self._service([FakeResult()])
        with cache_degradation_scope():
            matches = service.query_points_dense(vector=[0.1, 0.2, 0.3], using="bogus")
            self.assertEqual(matches, [])
            self.assertTrue(is_cache_degraded())

    def test_query_points_dense_without_vector_is_a_noop(self):
        service = self._service([FakeResult()])
        self.assertEqual(service.query_points_dense(vector=[]), [])
        self.assertEqual(self.session.calls, [])

    def test_query_points_rrf_is_dense_only_and_merges_branches(self):
        service = self._service(
            [
                FakeResult(
                    rows=[
                        {**_row(id="p1"), "score": 0.70},
                        {**_row(id="p2"), "score": 0.90},
                    ]
                ),
                FakeResult(
                    rows=[
                        {**_row(id="p1"), "score": 0.95},
                        {**_row(id="p3"), "score": 0.80},
                    ]
                ),
            ]
        )
        matches = service.query_points_rrf(
            system_prompt_vector=[0.1, 0.2, 0.3],
            system_prompt_sparse={"indices": [1], "values": [0.5]},
            user_prompt_vector=[0.4, 0.5, 0.6],
            user_prompt_sparse={"indices": [2], "values": [0.5]},
            query_filter=None,
            limit=2,
            prefetch_score_threshold=0.1,
        )

        self.assertEqual([m["id"] for m in matches], ["p1", "p2"])
        self.assertAlmostEqual(matches[0]["score"], 0.95)
        self.assertEqual(len(self.session.calls), 2)
        self.assertIn("system_prompt_embedding", self.session.calls[0][0])
        self.assertIn("user_prompt_embedding", self.session.calls[1][0])
        # Sparse inputs are accepted for port compatibility but never queried.
        self.assertNotIn("bm25", self.session.calls[0][0])

    def test_query_points_rrf_without_vectors_returns_empty(self):
        service = self._service([FakeResult()])
        self.assertEqual(service.query_points_rrf(limit=5), [])
        self.assertEqual(self.session.calls, [])

    # --------------------------------------------------------------- upsert
    def test_upsert_uses_exact_hash_conflict_update_and_vector_params(self):
        service = self._service([FakeResult(rows=[{"id": "saved-id"}])])
        saved = service.upsert(
            prompt="hello",
            response={"choices": []},
            prompt_vector=[0.1, 0.2, 0.3],
            exact_hash="hash-1",
            tenant_id="tenant-a",
            model="gpt-4o-mini",
            scope="TENANT",
            cacheable=True,
            created_at=100,
            expires_at=200,
            metadata={"temperature": 0.2, "prompt_version": "prompt-v3"},
        )

        self.assertEqual(saved, "saved-id")
        sql, params = self.session.calls[0]
        self.assertIn("ON CONFLICT (exact_hash) DO UPDATE SET", sql)
        self.assertIn("CAST(:prompt_embedding AS vector)", sql)
        self.assertEqual(params["prompt_embedding"], "[0.1,0.2,0.3]")
        self.assertEqual(params["exact_hash"], "hash-1")
        self.assertEqual(params["scope"], "TENANT")
        self.assertTrue(params["cacheable"])
        self.assertEqual(json.loads(params["metadata"])["temperature"], 0.2)
        self.assertEqual(params["prompt_version"], "prompt-v3")
        self.assertEqual(self.session.commits, 1)

    def test_upsert_rejects_dimension_mismatch_and_fails_open(self):
        service = self._service([FakeResult()])
        saved = service.upsert(
            prompt="hello",
            response={"choices": []},
            prompt_vector=[0.1, 0.2],
            exact_hash="hash-1",
        )
        self.assertIsNone(saved)
        self.assertEqual(self.session.calls, [])

    def test_upsert_failure_returns_none(self):
        service = self._service([RuntimeError("write failed")])
        self.assertIsNone(
            service.upsert(
                prompt="hello",
                response={"choices": []},
                prompt_vector=[0.1, 0.2, 0.3],
                exact_hash="hash-1",
            )
        )

    # -------------------------------------------------------------- hits/del
    def test_record_hit_increments_and_recomputes_retention(self):
        service = self._service(
            [
                FakeResult(
                    rows=[
                        {
                            "provider_cost": 0.01,
                            "latency_ms": 1000,
                            "token_count": 500,
                            "hit_count": 2,
                        }
                    ]
                ),
                FakeResult(rowcount=1),
            ]
        )
        self.assertTrue(service.record_hit("point-1"))
        select_sql, _ = self.session.calls[0]
        update_sql, params = self.session.calls[1]
        self.assertIn("FOR UPDATE", select_sql)
        self.assertIn("hit_count = :hit_count", update_sql)
        self.assertEqual(params["hit_count"], 3)
        self.assertGreater(params["retention_value"], 1.0)
        self.assertEqual(self.session.commits, 1)

    def test_record_hit_unknown_point_returns_false(self):
        service = self._service([FakeResult(rows=[])])
        self.assertFalse(service.record_hit("missing"))

    def test_delete_point_success_and_failure(self):
        service = self._service([FakeResult(rowcount=0)])
        self.assertTrue(service.delete_point("point-1"))
        self.assertIn("DELETE FROM llm_cache_vectors", self.session.calls[0][0])

        service = self._service([RuntimeError("db down")])
        self.assertFalse(service.delete_point("point-1"))

    # --------------------------------------------------------------- purge
    def test_purge_tenant_validation_and_dry_run(self):
        service = self._service([FakeResult(scalar_value=2)])
        with self.assertRaises(ValueError):
            service.purge_tenant(tenant_id=" ")
        with self.assertRaises(ValueError):
            service.purge_tenant(tenant_id="t", batch_size=0)

        plan = service.purge_tenant(tenant_id="t", dry_run=True)
        self.assertEqual(plan["matched"], 2)
        self.assertEqual(plan["deleted"], 0)
        self.assertEqual(len(self.session.calls), 1)

    def test_purge_tenant_deletes_in_batches_and_reports_hashes(self):
        service = self._service(
            [
                FakeResult(scalar_value=2),
                FakeResult(
                    rows=[
                        {"id": "p1", "exact_hash": "h1"},
                        {"id": "p2", "exact_hash": "h1"},
                    ]
                ),
            ]
        )
        plan = service.purge_tenant(tenant_id="t", dry_run=False, batch_size=5)
        self.assertEqual(plan["matched"], 2)
        self.assertEqual(plan["deleted"], 2)
        self.assertEqual(plan["point_ids"], ["p1", "p2"])
        self.assertEqual(plan["exact_hashes"], ["h1"])
        self.assertIn("RETURNING id, exact_hash", self.session.calls[1][0])

    # ----------------------------------------------------------- bulk evict
    def test_bulk_evict_requires_filter_positive_age_and_limit(self):
        service = self._service([FakeResult()])
        with self.assertRaises(ValueError):
            service.bulk_evict(dry_run=False, now=1000)
        with self.assertRaises(ValueError):
            service.bulk_evict(older_than_days=0, now=1000)

        service = self._service([FakeResult(scalar_value=5)])
        with self.assertRaises(ValueError) as ctx:
            service.bulk_evict(intent="x", limit=2, dry_run=False, now=1000)
        self.assertIn("above the 2 limit", str(ctx.exception))

    def test_bulk_evict_dry_run_and_real_sweep(self):
        service = self._service([FakeResult(scalar_value=3)])
        plan = service.bulk_evict(model="gpt-4o-mini", older_than_days=1, now=100_000)
        self.assertEqual(
            plan,
            {
                "matched": 3,
                "deleted": 0,
                "point_ids": [],
                "exact_hashes": [],
            },
        )
        sql, params = self.session.calls[0]
        self.assertIn("model = :p", sql)
        self.assertIn("created_at < :p", sql)
        self.assertEqual(params["p1"], 100_000 - 86400)

        service = self._service(
            [
                FakeResult(scalar_value=1),
                FakeResult(rows=[{"id": "p1", "exact_hash": "h1"}]),
                FakeResult(rowcount=1),
            ]
        )
        plan = service.bulk_evict(expired_only=True, dry_run=False, now=100_000)
        self.assertEqual(plan["matched"], 1)
        self.assertEqual(plan["deleted"], 1)
        self.assertEqual(plan["point_ids"], ["p1"])
        self.assertEqual(plan["exact_hashes"], ["h1"])
        self.assertIn("DELETE FROM llm_cache_vectors", self.session.calls[2][0])

    # ------------------------------------------------------------- eviction
    def test_evict_expired_flat_and_value_aware(self):
        service = self._service([FakeResult(rowcount=1)])
        with patch.object(config, "CACHE_RETENTION_ENABLED", False):
            service.evict_expired()
        self.assertEqual(len(self.session.calls), 1)
        self.assertIn("expires_at < :now", self.session.calls[0][0])
        self.assertEqual(self.session.commits, 1)

        service = self._service([FakeResult(), FakeResult()])
        with (
            patch.object(config, "CACHE_RETENTION_ENABLED", True),
            patch.object(config, "CACHE_RETENTION_PROTECT_THRESHOLD", 5.0),
            patch.object(config, "CACHE_RETENTION_GRACE_PERIOD_SECONDS", 60),
        ):
            service.evict_expired()
        self.assertEqual(len(self.session.calls), 2)
        self.assertIn("retention_value < :threshold", self.session.calls[0][0])
        self.assertIn("grace_cutoff", self.session.calls[1][1])

    def test_evict_over_capacity_respects_disabled_and_cap(self):
        service = self._service([FakeResult()])
        with patch.object(config, "CACHE_RETENTION_MAX_POINTS", 0):
            self.assertEqual(service.evict_over_capacity(), 0)
        self.assertEqual(self.session.calls, [])

        service = self._service(
            [
                FakeResult(scalar_value=10),
                FakeResult(rows=[{"id": "p1"}, {"id": "p2"}]),
            ]
        )
        with patch.object(config, "CACHE_RETENTION_MAX_POINTS", 8):
            self.assertEqual(service.evict_over_capacity(), 2)
        sql, params = self.session.calls[1]
        self.assertIn("COALESCE(retention_value, 0) ASC", sql)
        self.assertEqual(params["batch_size"], 2)

    def test_delete_expired_swallows_errors(self):
        service = self._service([RuntimeError("db down")])
        service.delete_expired()  # must not raise

    # ------------------------------------------------------------ misc/async
    def test_ensure_indexes_and_ping_fail_open(self):
        service = self._service([FakeResult(), FakeResult()])
        service.ensure_indexes()
        self.assertTrue(service.ping())

        service = self._service([RuntimeError("missing table")])
        service.ensure_indexes()  # logs warning, does not raise
        self.assertFalse(service.ping())

    # ------------------------------------------------------- hybrid sparse
    def test_query_points_rrf_hybrid_fuses_dense_and_fts_with_rrf(self):
        service = self._service(
            [
                FakeResult(
                    rows=[
                        {**_row(id="p1"), "score": 0.90},
                        {**_row(id="p2"), "score": 0.80},
                    ]
                ),
                FakeResult(rows=[{**_row(id="p2"), "score": 0.95}]),
                FakeResult(
                    rows=[
                        {**_row(id="p3"), "score": 5.0},
                        {**_row(id="p2"), "score": 1.0},
                    ]
                ),
                FakeResult(rows=[{**_row(id="p2"), "score": 3.0}]),
            ]
        )
        with patch.object(config, "PGVECTOR_RRF_K", 60):
            matches = service.query_points_rrf(
                system_prompt_vector=[0.1, 0.2, 0.3],
                user_prompt_vector=[0.4, 0.5, 0.6],
                system_prompt_text="refund policy",
                user_prompt_text="refund status",
                filter_payload={"model": "gpt-4o-mini"},
                limit=3,
            )

        self.assertEqual(matches[0]["id"], "p2")
        # RRF score: sys-dense rank2 + user-dense rank1 + sys-sparse rank2 + user-sparse rank1
        expected_p2 = 1 / 62 + 1 / 61 + 1 / 62 + 1 / 61
        self.assertAlmostEqual(matches[0]["score"], expected_p2, places=6)
        self.assertEqual([m["id"] for m in matches].count("p1"), 1)
        self.assertEqual([m["id"] for m in matches].count("p3"), 1)
        self.assertEqual(len(self.session.calls), 4)

        dense_sys_sql, dense_params = self.session.calls[0]
        self.assertIn("system_prompt_embedding", dense_sys_sql)
        self.assertIn("model = :p", dense_sys_sql)
        self.assertIn("gpt-4o-mini", dense_params.values())

        sparse_sys_sql, sparse_params = self.session.calls[2]
        self.assertIn("sparse_document @@", sparse_sys_sql)
        self.assertIn("ts_rank_cd(sparse_document", sparse_sys_sql)
        self.assertIn("plainto_tsquery('simple'", sparse_sys_sql)
        self.assertIn("sparse_embedding_version = :sparse_version", sparse_sys_sql)
        self.assertEqual(sparse_params["sparse_q"], "refund policy")
        self.assertEqual(sparse_params["sparse_version"], "pg-fts-simple-v1")
        self.assertIn("model = :p", sparse_sys_sql)
        self.assertEqual(self.session.calls[3][1]["sparse_q"], "refund status")

    def test_hybrid_disabled_falls_back_to_dense_cosine_merge(self):
        service = self._service(
            [
                FakeResult(rows=[{**_row(id="p1"), "score": 0.70}]),
                FakeResult(rows=[{**_row(id="p1"), "score": 0.95}]),
            ]
        )
        with patch.object(config, "PGVECTOR_HYBRID_ENABLED", False):
            matches = service.query_points_rrf(
                system_prompt_vector=[0.1, 0.2, 0.3],
                user_prompt_vector=[0.4, 0.5, 0.6],
                system_prompt_text="refund policy",
                user_prompt_text="refund status",
                limit=2,
            )

        self.assertEqual(matches[0]["id"], "p1")
        self.assertAlmostEqual(matches[0]["score"], 0.95)
        self.assertEqual(len(self.session.calls), 2)
        self.assertNotIn("sparse_document", self.session.calls[0][0])

    def test_upsert_populates_versioned_sparse_document(self):
        service = self._service([FakeResult(rows=[{"id": "saved-id"}])])
        saved = service.upsert(
            prompt="Explain refunds",
            system_prompt="You are a billing agent.",
            user_prompt="Explain refunds",
            response={"choices": []},
            prompt_vector=[0.1, 0.2, 0.3],
            exact_hash="hash-1",
            metadata={"sparse_embedding_version": "v1"},
        )

        self.assertEqual(saved, "saved-id")
        sql, params = self.session.calls[0]
        self.assertIn("sparse_document", sql)
        self.assertIn("to_tsvector('simple'", sql)
        self.assertEqual(
            params["sparse_document_text"],
            "You are a billing agent. Explain refunds",
        )
        # The backend's versioned FTS contract overrides the Qdrant BM25 tag.
        self.assertEqual(params["sparse_embedding_version"], "pg-fts-simple-v1")

    def test_pgvector_exposes_hybrid_capability_and_calibrated_threshold(self):
        service = self._service()
        with (
            patch.object(config, "PGVECTOR_HYBRID_ENABLED", True),
            patch.object(config, "PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE", 0.016),
            patch.object(config, "PGVECTOR_SEMANTIC_MIN_SCORE", 0.33),
        ):
            self.assertTrue(service.supports_hybrid)
            self.assertAlmostEqual(service.semantic_candidate_threshold, 0.016)
        with (
            patch.object(config, "PGVECTOR_HYBRID_ENABLED", False),
            patch.object(config, "PGVECTOR_SEMANTIC_MIN_SCORE", 0.33),
        ):
            self.assertAlmostEqual(service.semantic_candidate_threshold, 0.33)


class PgVectorAsyncWrapperTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_wrappers_delegate(self):
        session = FakeSession(
            [
                FakeResult(rows=[_row()]),  # search_exact
                FakeResult(rows=[_row()]),  # search_by_exact_hash
                FakeResult(rows=[{**_row(), "score": 0.9}]),  # dense
                FakeResult(rows=[{**_row(id="p1"), "score": 0.8}]),  # rrf sys
                FakeResult(rows=[{**_row(id="p2"), "score": 0.7}]),  # rrf user
                FakeResult(rows=[{"id": "saved"}]),  # upsert
                FakeResult(),  # delete_point
                FakeResult(
                    rows=[
                        {
                            "provider_cost": 0.0,
                            "latency_ms": 0,
                            "token_count": 0,
                            "hit_count": 0,
                        }
                    ]
                ),  # record_hit select
                FakeResult(rowcount=1),  # record_hit update
                FakeResult(scalar_value=0),  # bulk_evict count
                FakeResult(),  # evict_expired delete 1
                FakeResult(),  # evict_expired delete 2
                FakeResult(),  # ensure_indexes check
            ]
        )
        service = PgVectorCacheCollectionService(
            session_factory=lambda: session, vector_size=3
        )
        payload, pid = await service.search_exact_async("h")
        self.assertEqual(pid, "point-1")
        self.assertEqual(len(await service.search_by_exact_hash_async("h")), 1)
        self.assertEqual(
            len(
                await service.query_points_dense_async(
                    vector=[0.1, 0.2, 0.3], using="prompt_embedding"
                )
            ),
            1,
        )
        self.assertEqual(
            len(
                await service.query_points_rrf_async(
                    system_prompt_vector=[0.1, 0.2, 0.3],
                    user_prompt_vector=[0.1, 0.2, 0.3],
                    limit=2,
                )
            ),
            2,
        )
        self.assertEqual(
            await service.upsert_async(
                prompt="hello",
                response={"choices": []},
                prompt_vector=[0.1, 0.2, 0.3],
                exact_hash="h",
            ),
            "saved",
        )
        self.assertTrue(await service.delete_point_async("point-1"))
        self.assertTrue(await service.record_hit_async("point-1"))
        self.assertEqual(
            (await service.bulk_evict_async(intent="x", dry_run=True))["matched"], 0
        )
        await service.delete_expired_async()
        await service.ensure_indexes_async()
        await service.aclose()


if __name__ == "__main__":
    unittest.main()

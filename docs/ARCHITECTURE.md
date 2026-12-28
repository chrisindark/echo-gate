# Architecture

Echo Gate is a FastAPI service that presents an OpenAI-compatible
`chat/completions` API in front of several LLM providers, with a multi-level
semantic cache in front of the providers. A separate Next.js app in `web/` renders
the chat playground, trace explorer, and analytics dashboards.

## System components

| Component              | Where                                                                                                                   | Role                                                                                                                                                                                          |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| HTTP API               | `api/app/main.py`, `api/app/modules/*/*_controller.py`                                                                  | FastAPI app, middleware, routers.                                                                                                                                                             |
| Anthropic adapter      | `api/app/modules/anthropic/`                                                                                            | Bidirectional wire protocol adapter mapping Anthropic Messages format to internal chat models and SSE streaming events.                                                                       |
| Routing/cache core     | `api/app/modules/llm/llm_router_service.py`                                                                             | Owns the request lifecycle: exact cache, semantic cache, verification, provider call, cache write, logging.                                                                                   |
| Provider adapters      | `api/app/modules/llm/providers/`                                                                                        | One module per upstream (`openai`, `groq`, `openrouter`, `ollama`, `gemini`, `claude`, `mock`) mixed into `LlmProviderService`, which keeps only credentials and the `service_name` dispatch. |
| Embeddings             | `api/app/modules/embedding/embedding_service.py`                                                                        | Dense embeddings (via `inference-platform/` over HTTP) and sparse lexical embeddings (BM25, still local — see the inference platform section for why).                                        |
| Inference platform     | `api/app/modules/inference/inference_client.py`                                                                         | HTTP client for the shared model server: embeddings, reranking, relevance, NLI. Fail-open; owns role routing and error classification.                                                        |
| Redis cache            | `api/app/modules/redis/redis_service.py`                                                                                | Exact-match cache and quota counters.                                                                                                                                                         |
| Qdrant cache           | `api/app/modules/qdrant/llm_cache_collection_service.py`                                                                | Default vector cache collection `embeddings_multivector`: upsert, exact search, dense search, hybrid RRF search, expiry deletion.                                                             |
| pgvector cache (opt-in)| `api/app/modules/pgvector/llm_cache_pgvector_service.py`                                                                | Alternative selected by `CACHE_BACKEND=pgvector`: exact hash, dense fast path/candidates, Postgres-FTS sparse branches + RRF (`pg-fts-simple-v1`), upsert, retention/eviction. Qdrant remains default/reference (ADR 0004). |
| Intent + entities      | `api/app/modules/intent_classifier/`                                                                                    | LLM-based intent classification and regex-based entity extraction; scope/TTL decisions.                                                                                                       |
| Reranking/verification | `api/app/modules/reranking/reranker_service.py`, `api/app/modules/llm/cache_confidence.py`, `api/app/modules/verifier/` | Cross-encoder rerank, confidence gate, and the async judge/cross-encoder evaluators.                                                                                                          |
| Relational store       | `api/app/core/database.py`, `api/app/modules/*/*_model.py`, `alembic/`                                                  | SQLAlchemy models on PostgreSQL with Row-Level Security.                                                                                                                                      |
| Background workers     | `api/app/worker/celery_app.py`, `*/tasks.py`                                                                            | Celery worker + Beat: cache eviction, cost calculation, pending-request evaluation.                                                                                                           |
| UI                     | `web/`                                                                                                                  | Next.js 16 + React 19 observability dashboard.                                                                                                                                                |
| DI container           | `api/app/core/dependencies.py`                                                                                          | Builds every singleton service and tears them down on shutdown.                                                                                                                               |

## Module layout

```text
api/app/
  main.py                     FastAPI app, lifespan, middleware, router registration
  core/
    config.py                 Environment-backed settings (single Config instance)
    dependencies.py           DependencyContainer: constructs/shares services
    database.py               SQLAlchemy engines/sessions (read + write)
    rls.py                    Postgres RLS GUC context (tenant/user/system)
    middlewares.py            CorrelationId, SecurityHeaders, RequestRateLimit, RequestBodyLimit, User, TenantContext middleware
    guards.py                 llm_quota_guard (RPM/TPM/budget enforcement),
                              ApiKeyAuthGuard (tenant; strict + optional modes),
                              AdminApiKeyGuard (scoped admin)
    retry.py                  tenacity-based retry (status 408/429/5xx + timeouts)
    responses.py              BaseAPIResponse envelope
    time_ranges.py            Shared time-range resolution for read endpoints
    pricing.py                Per-provider/model token pricing
    constants.py              Version tags, scope hierarchy, prefixes
    logger.py                 Structured/colored logging + correlation IDs
  modules/
    anthropic/                Anthropic Messages API adapter (/api/v1/messages and /v1/messages)
    chat/                     chat schema + controller (the public completions API)
    llm/                      provider adapters, router service, prompts, confidence
    embedding/                dense + sparse embedding service
    inference/                HTTP client for the shared inference platform
    redis/                    Redis client wrapper
    qdrant/                   Qdrant client, cache collection service, controller, schema, tasks
    pgvector/                 Optional pgvector cache service + SQLAlchemy model (dense + FTS hybrid RRF, ADR 0004)
    intent_classifier/        intent LLM service, regex entity extractor, intent schema
    reranking/                cross-encoder reranker
    verifier/                 cross-encoder + judge + instruction verifier, controller
    gateway_requests/         trace model/schema/service/controller + evaluation task
    llm_usage/                usage model/schema/service/controller + cost task
    llm_quota/                quota rules model/service (Redis-backed enforcement)
                              + admin CRUD controller/service/schema (X-Admin-Key)
    analytics/                dashboard/latency aggregation
    shadow_cache/             shadow evaluation model/service/controller
                              (readiness summary + drill-down, CACHE_MODE=shadow)
    health/                   health, live, ready, worker probes
    api_keys/                 API key model/schema/service/controller (tenant identity)
    admin/                    admin API key model/service (scoped operator identity;
                              minted only by app/scripts/create_admin_key.py)
    conversation/             conversation/message model/service/controller (RLS-scoped conversations & chat history)
    prompt_optimization/      lossless compaction (whitespace, json-table, session-dedup), CCR, and headroom trimming
  worker/
    celery_app.py             Celery app, beat schedule, worker event-loop wiring
  scripts/                    One-off tools (seed, migrate embeddings, test runner)
```

Each feature module follows the same conventions: controllers stay thin, request
and response models live in `*_schema.py`, SQLAlchemy tables live in
`*_model.py`, and business logic lives in `*_service.py`.

## Request lifecycle

The primary public endpoints are `POST /api/v1/chat/completions` (OpenAI format) and `POST /api/v1/messages` (Anthropic format). Both endpoints run identical security and rate-limiting guards: `api_key_auth_optional_guard` followed by `llm_quota_guard`. A supplied `X-API-Key` or `Authorization: Bearer` credential must resolve to an active tenant key (otherwise `401`); omitting the credential proceeds under the `anonymous` tenant with standard quota ceilings.

For Anthropic requests, `AnthropicAdapter` normalizes the incoming payload to an internal `ChatCompletionRequest` and maps the resulting responses and streaming events back into the Anthropic specification.

Per-request directives can override gateway behavior:

- `cache_enabled: false` (or `X-EchoGate-Cache: false|bypass`): completely bypasses cache lookup (Steps 1–3 below) and cache write, serving directly from the provider with response header `X-Cache: BYPASS`.
- `cache_ttl`: overrides computed retention TTL across Redis and Qdrant.
- `retries`: overrides default provider retry attempts (`0` to `10`).

`generate_completion` runs these stages, recording a latency value for each.
Stage 0 performs pre-dispatch prompt optimization. Steps 1–3 are gated by
`CACHE_MODE` (only `active` reaches them), the per-request `cache_enabled` flag, and, within `active`, by their `USE_*`
flag; see [Shadow cache mode](#shadow-cache-mode):

0. **Prompt token optimization** — `self.prompt_optimizer.optimize(request)`.
   When enabled globally (`PROMPT_OPTIMIZATION_ENABLED`) or requested per call
   (`prompt_optimization` body parameter or `X-EchoGate-Prompt-Optimization` header),
   reduces input token footprint before semantic cache key generation and upstream
   dispatch via whitespace collapse, session deduplication, tool JSON array
   tabularization, CCR, and headroom trimming. Because optimization runs _before_
   exact and semantic hashing, compressed prompts achieve higher cache hit rates
   and save tokens upstream.
1. **Redis exact match** — `_get_redis_exact_match`. A versioned SHA-256 cache key
   over every request field that affects the answer (service, model, temperature,
   messages, tools, `response_format`, `stop`, `max_tokens`, penalties, scope IDs).
   Skipped entirely when `USE_REDIS_EXACT_MATCHING` is not `"true"`.
2. **Vector-cache exact match** — `_get_qdrant_exact_match` (name kept for
   compatibility) against the selected backend (`CACHE_BACKEND=qdrant` default,
   `pgvector` opt-in). Persistent secondary exact cache. On hit it warms Redis with
   the remaining TTL. Controlled by `USE_QDRANT_EXACT_MATCHING` (or
   `USE_PGVECTOR_EXACT_MATCHING`, which inherits the legacy flag when unset).
3. **Semantic search** — `evaluate_semantic_cache` (only when
   `USE_QDRANT_SEMANTIC_MATCHING == "true"`). This is the involved part:
   - Generate dense embeddings for the full prompt and dense+sparse embeddings for
     the system and user segments.
   - Build a backend-neutral filter (`app/core/cache_backend.py`) fixing
     `prompt_version`, `model`, `embedding_model`, `embedding_version`,
     `cache_key_version`, `cacheable`, non-expired `expires_at`, plus optional
     `response_format_hash`, `stop_hash`, and `completion_tokens <= max_tokens`,
     and the cache **scope** hierarchy (`GLOBAL`, `TENANT`, `USER`, `SESSION`,
     `CONVERSATION`). The active backend translates it to Qdrant filters or SQL.
   - **Fast path:** a single dense query on `prompt_embedding`. If the top score is
     ≥ the backend's dense threshold (`QDRANT_DENSE_SEARCH_HIGH_THRESHOLD` for
     Qdrant, `PGVECTOR_DENSE_SEARCH_HIGH_THRESHOLD` for pgvector; default `0.98`),
     return immediately and warm Redis — no rerank, no intent call (`QDRANT_FAST`).
   - **Hybrid path:** on Qdrant, an RRF query over system/user dense + sparse
     BM25 vectors. On pgvector (Phase 9.3), system/user dense cosine branches and
     Postgres-FTS lexical branches (`sparse_document @@ tsquery`, ranked by
     `ts_rank_cd`, versioned `pg-fts-simple-v1`) are fused with RRF
     (`PGVECTOR_RRF_K`). Only candidates scoring ≥ the backend's semantic floor
     (`QDRANT_SPARSE_SEARCH_HIGH_THRESHOLD` default `0.33`;
     `PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE` default `0.016` when pgvector hybrid is
     on, or `PGVECTOR_SEMANTIC_MIN_SCORE` for dense-only fallback) become eligible.
   - If there are eligible candidates, run **intent classification** (LLM) and
     **entity extraction** (regex), then **cross-encoder reranking**
     (`RerankerService`). The cross-encoder compares the request user segment to
     each candidate's user segment. Its base score is combined with bounded
     signal **factors** (model, service, intent, extracted metadata, entities,
     system prompt, temperature, instruction) — multiplied under the default
     `RERANKER_SCORING_MODE=multiplicative`, so a strong match can never collapse
     to zero through penalty stacking. The decomposition is attached to the top
     candidate as `score_breakdown` and persisted on the trace row. Its `details`
     records, per judged metadata field, the request and candidate values and the
     token overlap that produced the decision (`metadata_comparisons`), so a
     near-boundary rejection can be reconstructed from the trace alone.
     The extracted-metadata mismatch penalty (`0.05`/field, capped at `0.15`) is
     precision-load-bearing: near-duplicate prompts that differ only by one
     attribute (e.g. "check if a **key** exists" vs "…a **value** exists") score
     near-1.0 on the cross-encoder and are rejected _only_ by this factor. Do not
     weaken it or the `CACHE_CONFIDENCE_THRESHOLDS` high bounds from an offline
     sweep; tune them from live traces with
     `app/scripts/inspect_semantic_cache.py`.
   - The best candidate is passed to `CacheConfidenceEvaluator.evaluate`, which
     applies per-intent high/moderate thresholds and temperature rules. Accepted
     matches (`QDRANT_SEMANTIC`) are returned and cached in Redis; rejected matches
     become a miss.
   - Requests that declare `tools` bypass the semantic cache entirely so tool
     execution stays deterministic.
4. **Provider call** — `_call_provider_with_retry`. Retryable on timeouts/connection
   errors and HTTP 408/429/500/502/503/504 (tenacity, exponential jitter). On
   failure, if `USE_FALLBACK_LLM == "true"`, retry once against
   `FALLBACK_LLM_SERVICE`/`FALLBACK_LLM_MODEL`. Status 400/401/403/500 raise
   immediately (fatal).
5. **Cache write + logging (async)** — on a real (non-mock) response, cache
   persistence runs in a background `asyncio` task (`_background_save_cache` →
   Redis + Qdrant), plus usage logging (`_log_usage`) and trace logging
   (`_log_gateway_request`). The client is not blocked on any of it.

### Routing decisions recorded

`RoutingDecision` (`app/modules/gateway_requests/gateway_requests_schema.py`):

| Value             | Meaning                                                |
| ----------------- | ------------------------------------------------------ |
| `REDIS_EXACT`     | Served from Redis exact cache.                         |
| `QDRANT_EXACT`    | Served from the Qdrant exact cache.                    |
| `QDRANT_FAST`     | Served from the dense fast-path threshold.             |
| `QDRANT_SEMANTIC` | Served after hybrid search + rerank + confidence gate. |
| `LLM`             | Fresh provider response (cache miss).                  |
| `EMBEDDINGS`      | Primary `/v1/embeddings` call to inference-platform.   |
| `RERANK`          | Primary `/v1/rerank` call to inference-platform.       |

### Latency breakdown

`LatencyBreakdown` fields (all milliseconds, best-effort):
`redis_exact_ms`, `qdrant_exact_ms`, `embedding_gen_ms`, `qdrant_dense_ms`,
`qdrant_rrf_ms`, `intent_classify_ms`, `rerank_ms`, `cache_lookup_total_ms`,
`provider_ms`, `cache_write_ms`, `total_ms`.

## Shadow cache mode

`CACHE_MODE=shadow` is the pre-activation mode: operators can validate the
cache against real traffic before letting it answer. The serving path is
provider-only, so the cache contributes **zero latency** and cannot change a
response. All cache work happens in one background task per request.

Gating is centralized in `Config.cache_layer_enabled(layer)` (`redis`,
`qdrant_exact`, `qdrant_semantic`), which returns `False` unless
`CACHE_MODE == "active"`. The lookup and save primitives accept `force=True`,
used only by the shadow evaluator, so it can exercise every layer while nothing
on the serving path can read from the cache.

### Serving path in `shadow` mode

- The Redis exact, Qdrant exact, and semantic lookups are skipped; the request
  goes straight to the provider (`LLM` routing decision, reported as usual).
- No cache write is scheduled on the serving path. The shadow task owns the
  write, which guarantees the corpus is populated even when the replayed lookup
  matched.
- After the response is returned, the router schedules
  `LlmRouterService._background_shadow_evaluate` when
  `_should_run_shadow_evaluation` passes: mode is `shadow`, the response is a
  real (non-mock, non-overflowed) completion, and `SHADOW_SAMPLE_RATE` selects
  the request. The streaming path applies the same rule once the stream
  completes cleanly.
- A shadow failure is logged and swallowed. It can never surface to the client.

### Background evaluator

`_background_shadow_evaluate` replays the full pipeline and records one row in
`shadow_cache_evaluations`:

1. Await the sibling trace-logging task so `request_id` can be filled in when
   it has already finished.
2. Redis exact → Qdrant exact → `evaluate_semantic_cache`, all with
   `force=True`. The semantic stage is the same code the active path runs, so it
   covers the dense fast path, hybrid RRF, intent classification, cross-encoder
   rerank, and the confidence gate. The match type records which layer would
   have answered (`REDIS_EXACT`, `QDRANT_EXACT`, `QDRANT_FAST`,
   `QDRANT_SEMANTIC`) or `MISS`, along with the score inputs and per-stage
   latency breakdown.
3. **Write after lookup.** The order is deliberate: writing first would make the
   request match the entry it just created. The write goes to Redis and Qdrant
   with the same tenant/model/provider-sensitive keying as the active path.
4. Compare the cached text with the fresh answer when a match occurred. Identical
   text counts as equivalent without a judge call; otherwise
   `JudgeService.evaluate_equivalence` (gated by `SHADOW_JUDGE_ENABLED`) returns
   `True`/`False`/`None`, stored in `is_equivalent`.
5. Compute `projected_latency_saved_ms = provider_ms - cache_lookup_ms` for
   would-be hits and persist the row. The background task inherits the request's
   RLS context, so the insert is tenant-scoped like any other write.

### Reading the results

`GET /api/v1/shadow-cache/summary` aggregates a window into would-be hit rate, a
match-type breakdown, judge equivalence, projected latency savings, and
per-intent/per-model hit rates. `ShadowCacheService._evaluate_readiness` turns
those numbers into `READY` / `WARMING_UP` / `NOT_READY` using
`SHADOW_READINESS_MIN_EVALUATIONS`, `MIN_HIT_RATE`, and
`MIN_EQUIVALENCE_RATE`, with reasons for every failed floor. The analytics
dashboard renders that as its "Cache Readiness — Shadow Pipeline" section;
`GET /api/v1/shadow-cache/evaluations` backs drill-down.

When the indicator reports `READY`, set `CACHE_MODE=active` (and enable the
`USE_*` layers you want) and restart.

## Active-mode cache audit and calibration

In `CACHE_MODE=active`, `CACHE_AUDIT_ENABLED` and
`CACHE_AUDIT_SAMPLE_RATE` select a small share of approved semantic cache hits
for an out-of-band fresh-answer audit. The router returns the cached answer
immediately, then a background task asks the provider for a fresh completion,
compares both answers with the lightweight equivalence judge, and persists the
result in `cache_evaluations`. If the judge finds a mismatch and eviction is
enabled, the task attempts to remove the corresponding Qdrant point and Redis
entry; `evicted` is true only when every attempted deletion succeeds.

The hourly `calibrate_intent_thresholds` Celery task groups evaluated rows by
intent and applies eligible confidence thresholds as Redis overrides. The CLI
(`python -m app.scripts.calibrate_intent_thresholds`) supports a dry run and an
explicit `--apply`. Both use `task_db_session`, which establishes the trusted
system RLS context required to read audit rows across tenants. The serving path
reads overrides dynamically and otherwise falls back to configured thresholds.

Calibration is an empirical threshold sweep over observed audit samples, not a
formal conformal-prediction guarantee. In particular, the minimum sample floor
does not provide statistical evidence for very low target error rates.

## Shared inference platform

Dense embeddings, reranking, relevance, and NLI are served by a separate
deployable (`inference-platform/`, a sibling dependency root inside this repo,
packaged with uv and intended to move to its own repository) instead of being
loaded into the gateway process. One contract, two implementations: a native
FastAPI server for laptops and Infinity for GPU hosts. The same contract also
serves a `sparse` (BM25) role, which the gateway does not use yet — its existing
Qdrant collection holds vectors from the gateway's own tokenizer, so sparse stays
local here until that collection is rebuilt. `/classify` additionally supports
zero-shot labels (`mode: "zero-shot"`), which is how doc-nexus and agent-forge
classify without a generative model.

The native server ships as a CPU-only image plus a Helm chart
(`inference-platform/deploy/helm/inference-platform`); Infinity remains the
option for GPU hosts and real concurrency. Both answer the same contract, so the
gateway neither knows nor cares which one is behind `INFERENCE_BASE_URL`.

```
Local / Single-node:
gateway / doc-nexus / agent-forge
              │  INFERENCE_BASE_URL (http://localhost:7997)
              ▼
      inference-platform :7997     ollama :11434
      /embeddings /rerank         (generative: intent, judge)
      /classify /health

Production Split (inference-split.yml):
gateway / doc-nexus / agent-forge
      ├── INFERENCE_EMBED_URL    ──► inference-embed:7997   (/embeddings)
      ├── INFERENCE_RERANK_URL   ──► inference-rerank:7998  (/rerank)
      └── INFERENCE_NLI_URL      ──► inference-classify:7999 (/classify)
```

There is no in-process mode. `EmbeddingService` and `CrossEncoderService` only ever
hold an `InferenceClient`; the gateway does not depend on `sentence-transformers`
at all, so a second, differently-behaving code path cannot silently take over. In
production, setting `INFERENCE_EMBED_URL`, `INFERENCE_RERANK_URL`, and
`INFERENCE_NLI_URL` splits the three roles into independent containers with
separate connection pools and failure domains, eliminating cross-encoder
head-of-line blocking on cache embeddings.

### Roles

Requests are routed by **role**, not just by model id:

| Role        | Endpoint      | Consumer                                                 |
| ----------- | ------------- | -------------------------------------------------------- |
| `embed`     | `/embeddings` | `EmbeddingService` (prompt vectors for the Qdrant cache) |
| `rerank`    | `/rerank`     | `RerankerService.verify` (candidate rescoring)           |
| `relevance` | `/rerank`     | `JudgeService` (query-to-answer relevance)               |
| `nli`       | `/classify`   | `JudgeService` (contradiction/entailment)                |

Roles are not cosmetic. Two different cross-encoders back `rerank` and
`relevance`; without a role, an unpinned `/rerank` call is served by the engine's
_default_ reranker, so relevance would be scored by the wrong model. That
regression was caught end-to-end during the migration (relevance logits differed
by 11.4 before role routing landed). An explicit `INFERENCE_*_MODEL` pin takes
precedence and is required for the Infinity deployment, which routes by model id
only.

### Failure semantics

- **Strict at boot, fail-open at runtime.** `DependencyContainer.initialize()` ends
  with `InferenceClient.verify()`, which raises `InferenceConfigError` — and so
  stops the process — when no engine URL is configured, an endpoint is
  unreachable, a required role is not loaded, or the engine's embedding dim/model
  differs from `INFERENCE_EMBEDDING_DIM` / `EMBEDDING_MODEL_NAME`. A gateway with
  no working engine would otherwise answer every request from the provider, with
  no cache, while reporting itself healthy.
- **Fail-open on the serving path.** An unreachable engine is a cache miss, not a
  request failure: `evaluate_semantic_cache` catches `InferenceUnavailable`,
  records `mark_cache_degraded("inference_unavailable")` (surfacing as
  `X-Gateway-Degradation: cache_bypassed`), and the request proceeds to the
  provider. `RerankerService.verify` returns no candidates; the judge falls back
  to its defaults.
- **Primary capability outages are structured 503s.** The operator endpoint
  `POST /api/v1/verifier/predict/rerank` and the public data-plane endpoints
  `POST /v1/embeddings` / `POST /v1/rerank` (and `/api/v1` aliases) cannot fall
  back to another provider. An `InferenceUnavailable` there returns OpenAI-shaped
  `503` with `error_code: "inference_unavailable"`, `Retry-After`, and
  `X-Gateway-Degradation: hard_down`; an engine `4xx` maps to `400` with
  `error_code: "inference_invalid_request"`. Successful data-plane calls consume
  the same quota buckets (provider `inference`) and record usage and gateway
  traces (`RoutingDecision.EMBEDDINGS` / `RERANK`).
- **Fail-fast on connection refusal.** `InferenceUnreachable` is not retried:
  retrying a refused connection cannot succeed and would burn the latency budget
  (measured: the whole fail path is ~1-3ms instead of ~1s). Timeouts, throttling,
  and 5xx are retried `INFERENCE_MAX_RETRIES` times.
- **Score scale preserved.** The contract exposes normalized `score` and
  `probabilities`, but the gateway consumes `score_raw` and `logits`, because
  every existing threshold (`reranker` cutoffs, the `(raw + 10) / 4` relevance
  mapping, and the judge's own softmax) was calibrated on raw cross-encoder
  logits. Measured parity with the previous in-process path is float-exact (max
  abs diff ~5e-7); migrating thresholds onto the normalized scale is a separate
  change that needs recalibration, not a rename.
- **Alerts, not silence.** A runtime engine outage fails `check_inference` on
  `GET /api/v1/health/deps` (`"inference": "failed"`, overall `degraded`) while
  `/ready` stays green — the same policy as Redis and Qdrant: page someone, do not
  evict replicas that can still answer correctly.

### Image and process cost

Measured on the same Dockerfile (arm64, `docker image inspect`):

| Build                                                              | Image (docker-reported) |
| ------------------------------------------------------------------ | ----------------------: |
| Gateway, engine-backed                                             |              **0.71GB** |
| Single-stage predecessor (poetry + wheel cache in the image)       |                  1.04GB |
| Pre-removal build with in-process models (`sentence-transformers`) |                   9.4GB |

The ~8.7GB difference was `nvidia` CUDA libraries (3.3GB), `torch` (0.9GB) and
`triton` (0.8GB) plus transformers — GPU support these CPU-sized models never used
on the request path. Dropping the in-process path removed the dependency, not just
the install.

Of the 0.71GB floor, `onnxruntime` (59MB, for BM25) and numpy (70MB) are the
largest single items; the rest is grpcio, psycopg, cryptography, SQLAlchemy, and the
Celery/OpenTelemetry clients. Bytecode is deliberately kept (0.61GB without it):
pip compiles it at install time, `PYTHONDONTWRITEBYTECODE=1` stops the
interpreter writing more, and it halves cold import (2.4s → 1.17s). Going below
~0.7GB means moving BM25 off `onnxruntime`, which is a separate trade (tokenizer
fidelity against existing Qdrant vectors).

Sparse BM25 is deliberately excluded from the shared contract: `fastembed`'s
sparse vectors are tokenizer-coupled to the points already in Qdrant, so serving
them remotely would risk breaking hybrid search to save ~1ms.

## Prometheus observability

`GET /metrics` (Prometheus text exposition, not part of OpenAPI) is served by
`api/app/core/metrics.py` from a private `prometheus_client` registry when
`METRICS_ENABLED=true`:

- request rate/errors and latency histograms from the outer HTTP middleware,
  labelled by normalized route template (never raw ids or `/metrics` itself);
- cache hit rate and estimated time/cost saved by layer
  (`redis_exact`, `qdrant_exact`, `qdrant_semantic`, `qdrant_fast`), with live
  provider latency feeding the saved-time estimate;
- quota/bulkhead rejections by reason (`rpm`, `tpm`, `budget`, `concurrency`),
  provider errors, circuit-breaker state (`0=closed, 1=half_open, 2=open`,
  credential suffixes stripped), and Celery queue depth (0.5s Redis probe).

**Initialization and scrape failures are fail-open.** A broken import,
registry, render, or queue probe is logged and leaves the gateway serving; the
lifespan wraps `init_metrics()` in its own try/except. Dashboards live in
`deploy/observability/grafana/echo-gate-dashboard.json`; the Helm sub-chart
ships `ServiceMonitor` and `PrometheusRule` templates controlled by
`monitoring.{serviceMonitor,prometheusRule}.enabled`.

## Degradation contract & resilience architecture

Echo Gate is designed to be _degradable_, not _down_:

1. **Explicit Degradation States**:
   - `FULL` (`X-Gateway-Degradation: none`): Served via cache hit or primary provider completion.
   - `CACHE_DEGRADED` (`X-Gateway-Degradation: cache_bypassed`): Fail-open cache. A Redis or Qdrant failure is treated as a cache miss, proceeding directly to the provider without failing client requests. The fail-open sites (`RedisService.get`, `LlmCacheCollectionService.search_exact` / `query_points_rrf` / `query_points_dense`, and the semantic read in `LlmRouterService.evaluate_semantic_cache`) call `mark_cache_degraded` in `app/core/degradation.py`, so the state reflects what actually happened for that request.
   - `PROVIDER_FALLBACK` (`X-Gateway-Degradation: provider_fallback`): Primary provider failed or its circuit breaker was open; served by fallback provider or subsequent alias target.
   - `HARD_DOWN` (`503 Service Unavailable`): All candidate targets and fallbacks failed, or circuit breaker is open with no remaining targets.
   - The header is set on buffered JSON responses and on SSE streaming responses. For streams the router tags the first chunk before any bytes are written, so `provider_fallback` and `cache_bypassed` are visible even though the body is incremental. `provider_fallback` outranks `cache_bypassed`, and `cache_bypassed` is only reported when the answer actually came from a provider (a cache hit is never labelled bypassed).

2. **Per-Provider Circuit Breakers** (`app/core/circuit_breaker.py`):
   - Keyed per provider (`openai`, `gemini`, `groq`, `openrouter`, `ollama`, `claude`).
   - Tracks consecutive retryable failures (`408`, `429`, `500`, `502`, `503`, `504`, timeouts).
   - When tripped `OPEN`, fast-fails or skips to the next candidate immediately with zero latency penalty.
   - Transitions to `HALF_OPEN` after recovery timeout (`CIRCUIT_BREAKER_RECOVERY_TIMEOUT_SECONDS`) to probe upstream recovery.
   - A `HALF_OPEN` breaker admits a single probe; the router releases that permit (`release_probe`) on paths that never reach the provider, such as a shed bulkhead, so a busy gateway cannot strand a recovered provider in `HALF_OPEN` permanently.
   - A provider that dies _after_ the first streamed chunk is recorded as a failure too. Success is only counted once a stream completes, and failover is attempted only while no content, reasoning, or tool call has been emitted — after that the client gets a structured SSE error instead of a replayed answer.

3. **Bulkheads & Load Shedding** (`app/core/bulkhead.py`):
   - Global concurrency cap (`GLOBAL_MAX_CONCURRENCY`) and per-provider concurrency caps (`PROVIDER_MAX_CONCURRENCY`).
   - Fast load-shedding with HTTP 429 (`Retry-After`) when bulkheads saturate, preventing runaway latency or resource exhaustion.

4. **Dynamic Model Registry & Model Aliasing** (`app/modules/llm/model_registry.py`):
   - Dynamic model registry supporting runtime addition/removal of models and runtime availability toggles.
   - Model aliases (e.g. `fast`, `cheap`, `quality`) map to ranked lists of `(provider, model)` candidate pairs. Router tries candidates in priority order, skipping any whose breaker is open.
   - The same registry backs model discovery (`GET /v1/models`, `/api/v1/models` in `app/modules/llm/models_controller.py`), so clients see aliases, disabled flags, and per-provider availability without a second catalog to maintain.

5. **Request Timeout Budget Propagation**:
   - Accepts `X-Timeout-Budget-Ms` header; cuts short slow primary attempts to preserve budget for fallbacks and avoids futile retries.

6. **Quota Budget Advertisement**:
   - `LlmQuotaService.check_quota` returns a `QuotaStatus` (limits, remaining, window resets read from the live Redis TTLs) instead of only raising. The guard sets `X-RateLimit-*` on the injected response, and the chat controller re-applies them on the `StreamingResponse` because a stream replaces that response object.
   - Refusals reuse the same headers: `429` (RPM/TPM) and `503` (provider circuit open / bulkhead shed) carry `Retry-After`, derived from the window TTL or the breaker's remaining recovery time, so downstream clients can pace themselves.
   - When every candidate fails, the terminal `503` also carries `Retry-After`: the longest recovery window among the candidates' breakers (retrying before it expires would hit the same open breakers), else `RETRY_AFTER_DEFAULT_SECONDS`. Non-retryable classifications omit it.

## Cache scoping and TTL

Cache entries carry a `scope` and are only visible to queries at the same level or
narrower, per `SCOPE_HIERARCHY` (`app/core/constants.py`): `GLOBAL(4)` >
`TENANT(3)` > `USER(2)` > `SESSION(1)` > `CONVERSATION(0)`. At write time
`save_to_qdrant_cache` derives the actual scope from whichever identity fields are
present and clamps it down to the entity extractor's maximum allowed scope from
`get_tags_and_max_scope` — so sensitive entities cannot be stored too broadly.

TTL is chosen by `IntentClassifierService.calculate_ttl(intent, time_sensitivity)`:

- `time_sensitivity >= 0.9` or intent `finance_market` → **not cacheable**
  (`None`; the write is stamped with a negative TTL offset and `cacheable=false`).
- Otherwise the value comes from `INTENT_TTL_SECONDS` keyed by intent, defaulting
  to `general_query`. Examples: `weather` 5m, `product_info` 1h, most coding
  intents 24h, `greeting` 7d, `factual_static` 30d.

`CacheConfidenceEvaluator` gates moderate rerank scores: high score always
accepted; moderate accepted only at a middling temperature (0.6–1.6) and only for
subjective intents (`chitchat`, `greeting`); everything else rejected.

### Value-aware retention

The intent TTL is the floor, not the verdict. At write time
`save_to_qdrant_cache` records what the entry is worth — `provider_cost` from
`app/core/pricing.py`, `latency_ms` from the provider span, `token_count` from
usage — and `app/modules/qdrant/retention_policy.py` turns that into a stretched
TTL and a `retention_value` score. The multiplier is
`(1 + log10(1 + cost * 100)) * (1 + latency_ms / 1000)`, capped by
`CACHE_RETENTION_MAX_TTL_SECONDS`, so a free fast answer keeps its intent TTL
while an expensive slow one can reach 30 days.

Serving-time hits bump `hit_count` and re-score the point in a background task
(Qdrant has no atomic counter, so it is a read-modify-write that may be lost —
it only affects eviction priority). The eviction task
(`delete_expired_vectors`) no longer issues a flat `expires_at < now` delete.
Expired entries below `CACHE_RETENTION_PROTECT_THRESHOLD` (and legacy points
with no score) are deleted immediately, protected entries get
`CACHE_RETENTION_GRACE_PERIOD_SECONDS`, and when
`CACHE_RETENTION_MAX_POINTS` is set the overflow is removed lowest
`retention_value` first. `CACHE_RETENTION_ENABLED=false` restores the old sweep.
Entries past `expires_at` are never served regardless — retention only decides
when the vector storage is reclaimed.

### Natural streaming playback and pacing

When replaying cached responses over SSE streams (`stream: true`), returning the entire answer in a single monolithic SSE event causes jarring UI flashes on typewriter-style chat interfaces. Echo Gate uses natural streaming playback:

- **Token/Word Chunking**: `split_content_into_natural_chunks` partitions cached content into natural word groups (`STREAM_CACHE_WORDS_PER_CHUNK`, default 3) with exact preservation of characters, newlines, CJK characters, and markdown syntax.
- **Micro-Interval Pacing**: Chunks are emitted with micro-interval pacing (`STREAM_CACHE_PACING_DELAY_MS`, default 8.0ms) simulating active generation.
- **Client Opt-Out**: Clients desiring immediate delivery can pass `X-EchoGate-Stream-Pacing: off` or `stream_pacing: false`, or specify a custom millisecond delay via header or `stream_pacing_delay_ms`.

### Instant cache delivery

A `stream: true` request normally replays a cache hit as progressive SSE chunks. A caller that only wants the raw answer immediately without stream parsing can pass `X-Cache-Prefer: instant`:

- The controller runs `LlmRouterService.get_instant_cache_hit` _before_
  building a `StreamingResponse`. Redis exact → Qdrant exact (with the usual
  Redis backfill) → semantic lookup, the same order and gates as the streaming
  path, and the same hit counting, usage/trace logging, and audit sampling.
- A hit is returned as one `ChatCompletionResponse` JSON body with
  `X-Cache: HIT`. A miss returns `None`, and the controller streams from the
  provider with `skip_cache_lookup=True`, so the lookups that already missed are
  not repeated (embedding + intent classification are the expensive part).
- `shadow` mode never serves an instant hit, because it never reads the cache.

## Prompt token optimization pipeline

The optimization pipeline (`app/modules/prompt_optimization/prompt_optimizer.py`) is an opt-in pre-processing stage that compresses prompt tokens prior to semantic cache key generation, vector indexing, and upstream LLM dispatch. Because it runs _before_ exact and semantic cache hashing, compacted prompts achieve higher cache hit rates and lower time-to-first-token (TTFT).

Optimization can be triggered globally via `PROMPT_OPTIMIZATION_ENABLED=true` or opted into per request via the `prompt_optimization` body parameter or the `X-EchoGate-Prompt-Optimization` HTTP header.

### 1. Lossless & Rule-Based Compaction

- **Whitespace Compaction (`whitespace`)**: Collapses excessive horizontal runs of spaces and tabs to single spaces and clamps runs of 3+ newlines to 2. Markdown code fences (``` and ~~~) are parsed and protected so indentation and code structure remain intact; inline code backticks are similarly preserved.
- **Session Turn Deduplication (`session-dedup`)**: Identifies and removes consecutive identical turns in multi-turn conversational histories while preserving compound tool call-response pairings and the active user prompt.
- **Tool-Result Tabularization (`json-table`)**: Rewrites large uniform JSON arrays returned from tool calls into compact markdown pipe tables, stripping repetitive key strings across objects. Enforces a strict size-reduction invariant: if the formatted markdown table is not strictly smaller in characters than the original JSON string, the transformation is aborted.

### 2. Context Window & Headroom Management

- **Conversation Context Reduction (`ccr`)**: For long multi-turn sessions exceeding the retention window, CCR retains the initial system prompt and recent $N$ conversational turns (`ccr_keep_last_n_turns`, default 5) in full fidelity, while intermediate turns are either condensed into a compact briefing marker (`ccr_strategy="condense"`) or dropped with a context reduction notice (`ccr_strategy="drop"`).
- **Dynamic Headroom Trimmer (`headroom_trim`)**: Dynamically computes the target model's context window limit (configured via `MODEL_CONTEXT_WINDOWS_JSON` or built-in model defaults) minus the requested `max_tokens` (or completion token estimate) and a configurable safety buffer (`headroom_buffer_tokens`, default 100). If the accumulated prompt exceeds this token budget, the oldest intermediate turns are pruned to ensure the prompt fits safely within the provider's token limits without runtime truncation errors.

### 3. Lossy Prompt Compression (Phase C)

- **HTTP Offload to Inference Platform**: To maintain the non-negotiable architectural invariant of zero in-process ML models inside the gateway, lossy prompt compression is offloaded to `inference-platform/` over HTTP via `POST /compress`.
- **Supported Methods**:
  - `lexical`: Fast token pruning targeting a retention ratio (`compress_rate`, default 0.5) while preserving code blocks and critical structural tokens.
  - `extractive`: Sentence embedding centroid ranking using semantic cross-encoders to select the highest-information sentences up to the target token ceiling.
- **Fail-Open Resilience**: If the compression service is unreachable or errors, the pipeline fails open and forwards the original prompt without breaking request serving.

### 4. Optimization Telemetry

When prompt optimization applies modifications that save tokens or characters:

- The response header `X-EchoGate-Prompt-Optimization` is set to `applied`.
- The response header `X-EchoGate-Prompt-Savings` reports the savings as `tokens=<saved_tokens>,chars=<saved_chars>` (e.g. `tokens=12,chars=48`).

## Stateful conversations architecture

The conversation module (`app/modules/conversation/`) provides persistent multi-turn thread management and chat execution across all supported LLM providers.

### 1. Storage & Multi-Tenant Isolation

Conversations and their messages are persisted in PostgreSQL:

- `conversations`: Primary thread record storing `id`, `user_id`, `tenant_id`, `title`, and timestamps.
- `messages`: Individual conversational turns storing `id`, `conversation_id`, `role`, `content`, and `created_at`.

Both tables enforce PostgreSQL Row-Level Security (RLS) under the non-owner role. Requests authenticate via `X-API-Key` (resolving tenant and user identity) or anonymous session fingerprints. Cross-tenant or unauthorized reads/writes fail closed with HTTP 404.

### 2. Atomic Turn Lifecycle & Streaming

When a client sends a message via `POST /api/v1/conversations/{conversation_id}/chat`:

- Historical messages are loaded from the database in chronological sequence.
- The new user message is appended to the message list.
- If prompt optimization is active, the assembled thread is optimized.
- **Non-Streaming (`stream: false`)**: The completion is resolved via `LlmRouterService`. Both the user message and assistant reply are persisted atomically to PostgreSQL within the active transaction. If upstream provider execution fails, the turn rolls back.
- **Streaming (`stream: true`)**: Real-time SSE chunks (`ChatCompletionChunk`) are yielded to the client immediately. Concurrently, an in-memory streaming accumulator gathers the full assistant reply. Upon stream conclusion (`data: [DONE]`), the assembled response and user prompt are committed to the database.

### 3. Web UI Integration

The Next.js 16 frontend provides a dedicated Conversations interface at `/conversations` (`web/src/app/conversations/page.tsx`) with a collapsible conversation sidebar (`web/src/components/conversation-sidebar.tsx`) supporting:

- Grouped chronological threads (Today, Yesterday, Previous 7 Days, Older).
- Inline conversation title renaming (`PATCH /api/v1/conversations/{id}`).
- Conversation deletion with cascade message removal (`DELETE /api/v1/conversations/{id}`).
- Deep-linking and thread restoration via query parameter `?c=<conversation_id>`.
- Expandable thinking / reasoning blocks for reasoning-capable models.
- Real-time prompt optimization savings badges and cache status indicators.

Alongside Conversations, the root route `/` (`web/src/app/page.tsx`) provides a standalone single-turn Playground for prompt engineering, structured schema validation, parameter tuning, and raw trace replay via `?hash=<exact_hash>`.

## Multi-tenancy (Postgres RLS)

The app connects as a non-owner role (`DB_APP_ROLE`, default `echo_gate_app`), so
Row-Level Security applies to every statement. Per transaction, `app/core/rls.py`
sets three transaction-local GUCs:

- `app.current_tenant` — the acting tenant.
- `app.current_user` — the acting user (optional).
- `app.rls_system` — `'on'` for trusted background jobs that must cross tenants.

Identity resolution order (`TenantContextMiddleware`): `X-API-Key`, or its
`Authorization: Bearer` alias, resolved server-side to a tenant/user; an
explicit `X-API-Key` wins when both are present. With no credential the request
is the `anonymous` tenant. With no context set, every policy comparison is `NULL`
and no rows are visible (fail-closed). New rows are stamped with the active
tenant/user when the caller leaves them unset. See
[DATA_MODEL.md](DATA_MODEL.md) for the policy shapes per table.

`X-API-Key`/`Authorization: Bearer` is the only source of tenant and user
identity, and the only tenant-scoped credential. There is deliberately no
`X-Tenant-ID`/`X-User-ID` header path: those headers are caller-supplied, so
honouring them meant anyone who could reach the gateway could pick the tenant its
request ran as. The request body cannot supply identity either —
`tenant_id`/`user_id` are not body fields, and `user` in the body is not read for
identity or billing. The RLS context therefore
always traces back to one API key row, and keyed callers rate-limit on their key.
Anonymous callers rate-limit on a per-caller fingerprint (hashed client address,
preferring the first `X-Forwarded-For` hop, plus an optional `X-Session-ID`), so
they never share a single bucket; that fingerprint is not an identity and never
reaches the RLS context.

`X-Admin-Key` is deliberately **not** part of that resolution chain: admin keys
are stored apart from tenant keys, so they never become a tenant identity. Admin
routes authenticate with `AdminApiKeyGuard`, which enforces a scope and hands a
resolved identity to the service. Services that need to cross tenants run in
`system_rls_context()`, which disables RLS for the transaction — so
`LlmQuotaRuleService` refuses to open a session without a resolved
`AdminKeyIdentity`, turning a forgotten or mis-wired guard into a loud error
rather than a silent bypass.

## Background workers (Celery)

`app/worker/celery_app.py` includes task modules from `llm_usage`,
`gateway_requests`, and `qdrant`. Each prefork child initializes its own event loop
and the `DependencyContainer` once (`worker_process_init`), because the async
clients are loop-bound; `run_async` runs task coroutines on that loop.

Registered Beat tasks:

| Task                                                           | Schedule (as coded) | Purpose                                                                                   |
| -------------------------------------------------------------- | ------------------- | ----------------------------------------------------------------------------------------- |
| `app.modules.llm_usage.tasks.process_uncalculated_costs`       | every 5 min         | Fill in `cost` for usage logs where `cost_calculated` is false.                           |
| `app.modules.gateway_requests.tasks.evaluate_pending_requests` | every 1 min         | Evaluate `PENDING` traces with the judge/cross-encoder to flag false-positive cache hits. |
| `delete_expired_vectors` (qdrant)                              | every 5 min         | Delete expired points from the Qdrant cache collection.                                   |

`deploy/compose/docker-compose.yml` (under the `core` profile) starts both a
`celery_worker` and a `celery_beat` service, so scheduled tasks run under
`docker compose --profile core -f deploy/compose/docker-compose.yml up`. The
`ui` profile runs the Next.js observability UI from `web/Dockerfile`.

## Health and observability

- `GET /` returns app metadata.
- `GET /api/v1/health` — basic healthy/version.
- `GET /api/v1/health/live` — process liveness.
- `GET /api/v1/health/ready` — **gating**. Postgres only (1s timeout; 503 on
  failure). See the tiering note below.
- `GET /api/v1/health/deps` — **non-gating** roll-up for alerting: Postgres,
  Redis, Qdrant, Celery broker and workers. Always 200; read the `status` field
  (`healthy` / `degraded` / `unhealthy`).
- `GET /api/v1/health/worker` and `/api/v1/health/celery` — Celery broker + workers.

### Probe tiering

The probes are tiered by _what breaks_, not by _what is configured_. `/ready`
gates on Postgres alone because that is the only dependency whose failure makes
the gateway answer **incorrectly** rather than merely slower:

- **Redis** — `LlmQuotaService.check_quota` catches the failure and falls back to
  an unlimited budget; cache reads are wrapped so a miss becomes a provider call.
- **Qdrant** — a failed lookup is logged and treated as a cache miss.
- **Postgres** — `get_applicable_limits` reads quota rules through `SessionLocal`
  with no handler, so the error escapes as a 500 on every chat request; and
  `resolve_api_key` swallows the database error and returns `None`, which
  `ApiKeyAuthGuard` reports as a 401 for a key that is in fact valid.

Redis and Qdrant stay on `/deps` so a cache blip is still visible to an operator
without evicting every replica and converting graceful degradation into an
outage.

- Every response carries `X-Correlation-ID` and `X-Request-ID`; the chat response
  also exposes `X-Cache`.
- Structured access logs include method, path, status, duration, and client IP.

## Known gaps and discrepancies

These are real today; documented rather than silently changed.

Former gaps (conversation router unmounted, README model drift, anonymous
shared rate-limit bucket, `.env.example` key drift, scheduled-task mismatch,
analytics charting — Recharts landed in `web/`) have been resolved; the
record lives in [`docs/archive/ROADMAP_HISTORY.md`](archive/ROADMAP_HISTORY.md).

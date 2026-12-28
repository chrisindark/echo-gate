# Configuration

`api/app/.env.example` is the annotated template an operator copies and edits.
[`ENV_VARS.md`](ENV_VARS.md) is the generated index of every variable the code
reads — including internal ones that are not templated in the example — with type,
default, and source module. `api/app/core/config.py` remains authoritative for
defaults, aliases (`INFERENCE_CLASSIFY_URL` → `INFERENCE_NLI_URL`), and resolution
logic. This page covers what a key/value list cannot: how config loads, what
`CACHE_MODE` means, how the inference platform and retention behave, and which
variables matter operationally.

Copy the example and edit it:

```bash
cp api/app/.env.example api/app/.env.development
```

## How configuration is loaded

1. `api/app/__init__.py` reads `PYTHON_ENV` (default `development`) and loads the
   environment file **before** any application submodule imports, so module-level
   constants and the config singleton all see it. Resolution is one file per
   environment: `api/app/.env.<PYTHON_ENV>` (or repo-root `.env.<PYTHON_ENV>`);
   only when that file is absent does it fall back to `api/app/.env` / repo-root
   `.env`. `test` never falls back to a developer env file.
2. For local development (`PYTHON_ENV=development`), `api/app/.env.development` is the single
   source of truth: host-native `uvicorn`/`dev.sh` and the Docker dev stack
   (`docker-compose.dev.yml`) load the same file. Compose injects it via
   `env_file` and overrides only container-network hostnames (`DATABASE_URL`,
   `REDIS_URL`, `QDRANT_URL`, `INFERENCE_BASE_URL`, Celery URLs) in
   `environment`; provider keys, model settings, cache flags, and feature toggles
   come from `.env.development`.
3. `api/app/core/config.py` instantiates a single module-level `config` object that
   reads from the environment. `config.load()` is called again in the FastAPI
   lifespan, so env-file values are in effect at startup. The Celery app
   (`api/app/worker/celery_app.py`) performs the same env-file load.

Anything not set falls back to the default in `config.py`.

> **Boolean flags are strings.** `USE_REDIS_EXACT_MATCHING`,
> `USE_QDRANT_EXACT_MATCHING`, and `USE_QDRANT_SEMANTIC_MATCHING` default to
> `"false"`, so **all cache layers are off unless you set them to the literal
> string `"true"`** (case-insensitive). `USE_PGVECTOR_EXACT_MATCHING` /
> `USE_PGVECTOR_SEMANTIC_MATCHING` govern the pgvector backend and inherit the
> matching `USE_QDRANT_*` flag when unset. `USE_FALLBACK_LLM` defaults to `"true"`.

## Cache mode

`CACHE_MODE` is the top-level switch. All three serving-path gates go through
`Config.cache_layer_enabled(layer)`, which returns `False` unless
`CACHE_MODE == "active"` and the underlying service is enabled.

| Mode       | Behaviour                                                                                                                                                                                          |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `disabled` | No cache reads, no cache writes. Every request hits the provider.                                                                                                                                  |
| `shadow`   | Requests hit the provider; a background task replays the full pipeline, logs what _would_ have happened to `shadow_cache_evaluations`, and still writes embeddings + responses to warm the corpus. |
| `active`   | Normal serving path: Redis exact → vector-cache exact → semantic (`CACHE_BACKEND=qdrant` default or `pgvector` with dense+Postgres-FTS hybrid RRF), per the `USE_*` flags, with background cache writes. |

Resolution rules (`api/app/core/config.py`):

1. An explicit `CACHE_MODE` (case-insensitive) wins.
2. An unrecognized value logs a warning and falls through to rule 3.
3. When unset, it is derived from the legacy `USE_*` flags: `active` if any is
   `"true"`, otherwise `disabled`. This keeps deployments created before
   `CACHE_MODE` existed working unchanged.

`CACHE_MODE=disabled` disables every cache service regardless of individual flags,
while `shadow` / `active` only initialize the external services enabled by their own
settings. So `CACHE_MODE=shadow` with Redis, Qdrant, and inference all off behaves
like an LLM-only gateway.

## Operational knobs

These are the variables worth knowing by name. For the complete set — including
every prompt-optimization, shadow, audit, telemetry, and webhook knob — see the
generated [`ENV_VARS.md`](ENV_VARS.md) or the annotated `api/app/.env.example`.

### Network and request shields

| Variable                            | Default   | Why it matters                                                                                                                     |
| ----------------------------------- | --------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `SECURITY_HEADERS_ENABLED`          | `true`    | Adds CSP, HSTS, `nosniff`, frame denial, Referrer-Policy and Permissions-Policy to responses; docs paths get a Swagger-compatible CSP. |
| `REQUEST_RATE_LIMIT_ENABLED`        | `true`    | Generic per-IP fixed-window limiter ahead of identity resolution, returning `429` with `Retry-After` and `X-RateLimit-*` headers.   |
| `REQUEST_RATE_LIMIT_MAX_REQUESTS`   | `600`     | Requests allowed per client IP per window. Best-effort per instance (pair with edge/WAF limits).                                    |
| `REQUEST_RATE_LIMIT_WINDOW_SECONDS` | `60`      | Rate-limit window length in seconds.                                                                                               |
| `MAX_REQUEST_BODY_BYTES`            | `4194304` | Maximum request body size in bytes; oversized requests are rejected with `413` before parsing. Set to `0` to disable.               |

### Identity and storage

| Variable                                                         | Why it matters                                                                                                               |
| ---------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `DATABASE_URL`                                                   | **Must be the non-owner app role** (`echo_gate_app`) so RLS applies.                                                         |
| `DATABASE_URL_READ`                                              | Read connection; defaults to `DATABASE_URL`.                                                                                 |
| `MIGRATION_DATABASE_URL`                                         | Owner credentials, read **only by Alembic**, never by the app.                                                               |
| `DB_APP_ROLE` / `DB_APP_PASSWORD`                                | Role the baseline migration provisions.                                                                                      |
| `CACHE_BACKEND`                                                  | `qdrant` (default, reference) or `pgvector` (opt-in; shares Postgres and needs the `vector` extension; dense + FTS hybrid RRF). |
| `REDIS_URL`, `QDRANT_URL`, `QDRANT_API_KEY`                      | Redis and Qdrant cache backends (Qdrant when `CACHE_BACKEND=qdrant`).                                                       |
| `QDRANT_COLLECTION_NAME`                                         | Default `embeddings_multivector`. Point at a migrated collection (`..._v2`) and restart to complete an embedding-model swap. |
| `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`                     | Default Redis DB 1.                                                                                                          |
| `SUPABASE_URL`, `SUPABASE_AUTH_ENABLED`, `SUPABASE_JWT_AUDIENCE` | Optional Supabase auth and user-key surface. Disabled by default.                                                            |

### Providers and routing

| Variable                                                                                                 | Why it matters                                                         |
| -------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| `DEFAULT_LLM_SERVICE`                                                                                    | `google-genai` when the request omits a provider.                      |
| `USE_FALLBACK_LLM`, `FALLBACK_LLM_SERVICE`, `FALLBACK_LLM_MODEL`                                         | Primary→fallback switchover on the blocking and streaming paths.       |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `CLAUDE_API_KEY`, `OLLAMA_URL` | Upstream credentials and local endpoint.                               |
| `LLM_MAX_RETRIES`, `RETRY_BACKOFF_INITIAL_SECONDS`, `RETRY_BACKOFF_MAX_SECONDS`                          | Retry policy.                                                          |
| `ALLOWED_MODELS_JSON`, `MODEL_ALIASES_JSON`, `MODEL_CONTEXT_WINDOWS_JSON`                                | Runtime allowlist extension, alias routing, and headroom-trim budgets. |

Retries apply only to timeouts/connection errors and HTTP 408/429/500/502/503/504
(`api/app/core/retry.py`). 400/401/403 are fatal and short-circuit the fallback.

### Bring-Your-Own-Key (BYOK)

| Variable                            | Default | Why it matters                                                                    |
| ----------------------------------- | ------- | --------------------------------------------------------------------------------- |
| `BYOK_ENABLED`                      | `false` | Enables tenant-owned provider credentials and their self-service routes.          |
| `BYOK_MASTER_KEY`                   | `""`    | Key-encryption key; **required** when BYOK is enabled (startup fails without it). |
| `BYOK_MASTER_KEY_V{n}`              | unset   | Per-version KEK for KEK rotation (`BYOK_MASTER_KEY_V2`, …); v1 falls back to `BYOK_MASTER_KEY`. |
| `BYOK_LAST_USED_THROTTLE_SECONDS`   | `300`   | Minimum interval between `last_used_at` writes per credential.                    |
| `EVENTS_WEBHOOK_BYOK_CREDENTIAL_*`  | `""`    | Webhook destinations for `created` / `revoked` / `used` metadata events.           |

Tenant credentials take precedence over the platform keys above: the env key is
used **only** when the tenant has no credential for that provider. A credential
that exists but is revoked or cannot be decrypted fails the request closed
(`403`, `error_code: byok_credential_unavailable`) instead of billing the
operator. See the [BYOK guide](BYOK.md) for precedence, revocation, cache-hit
behavior, and the host-compromise limitation.

### Resilience

| Variable                                   | Default   | Why it matters                                   |
| ------------------------------------------ | --------- | ------------------------------------------------ |
| `CIRCUIT_BREAKER_ENABLED`                  | `true`    | Per-provider open/half-open/closed breaker.      |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD`        | `5`       | Consecutive retryable errors before OPEN.        |
| `CIRCUIT_BREAKER_RECOVERY_TIMEOUT_SECONDS` | `30`      | Wait before a HALF_OPEN probe.                   |
| `GLOBAL_MAX_CONCURRENCY`                   | `100`     | Global bulkhead; excess load is shed with `429`. |
| `PROVIDER_MAX_CONCURRENCY`                 | `25`      | Per-provider bulkhead.                           |
| `BULKHEAD_ACQUIRE_TIMEOUT_SECONDS`         | `0.0`     | How long to wait before shedding.                |
| `STREAM_MAX_CONTENT_BYTES`                 | `2097152` | Guardrail on the streaming accumulator.          |
| `DEFAULT_TIMEOUT_BUDGET_MS`                | `0`       | Server-side fallback for `X-Timeout-Budget-Ms` (`0` = disabled). |
| `MAX_COMPLETION_TOKENS_CAP`                | `2000000` | Hard ceiling on caller-supplied `max_tokens`.    |
| `PII_SCRUBBING_ENABLED`                    | `false`   | Global default for Stage 0 pre-routing PII scrubbing (`redact_pii`). |
| `PII_SCRUBBING_ENTITIES`                   | `email,phone,credit_card,ssn,iban` | Entity types masked prior to cache/routing/logging. |

On serverless deployments the platform deadline is shorter than a long LLM
stream: the Vercel function in this repo sets `maxDuration: 60`. Set
`DEFAULT_TIMEOUT_BUDGET_MS` below that (for example `55000`) so requests fail
with a 504 before the platform terminates them. Individual callers can still
override the budget with `X-Timeout-Budget-Ms`.

### Inference platform

`INFERENCE_BASE_URL` is how dense embeddings, reranking, relevance, and NLI are
served: they live in `inference-platform/` and answer over HTTP. Nothing is loaded
in-process, so this is not optional — with no engine configured the gateway refuses
to start. That startup check is deliberately fail-closed (a cache-less process is a
misconfiguration), but it does not change the request-time contract: once the
gateway is running, an inference outage is fail-open and degrades to a direct
provider call.

| Variable                    | Default | Why it matters                                                                     |
| --------------------------- | ------- | ---------------------------------------------------------------------------------- |
| `INFERENCE_BASE_URL`        | empty   | Required at boot when `INFERENCE_ENABLED` is active.                               |
| `INFERENCE_*_URL`           | derived | Optional per-role overrides (`EMBED`, `RERANK`, `RELEVANCE`, `NLI`).               |
| `INFERENCE_*_MODEL`         | empty   | Pin a model per role; required by gateways that route by model id only (Infinity). |
| `INFERENCE_EMBEDDING_DIM`   | `384`   | Locked into the Qdrant collection; startup fails when the engine disagrees.        |
| `INFERENCE_TIMEOUT_SECONDS` | `5.0`   | Per-attempt budget, clamped to `0.1`–`120`.                                        |
| `INFERENCE_MAX_RETRIES`     | `1`     | Retries for 5xx/throttling/timeouts; a refused connection is never retried.        |

- **Strict at boot.** `InferenceClient.verify()` raises when no URL is configured,
  an endpoint is unreachable, a required role is not loaded, or the engine's
  embedding dim / model id disagrees with `INFERENCE_EMBEDDING_DIM` /
  `EMBEDDING_MODEL_NAME`. Without that check the process would answer everything
  from the provider with no cache while `/ready` stayed green.
- **Fail-open at runtime.** An unreachable engine is a cache miss: the provider
  serves the request, `X-Gateway-Degradation` reports `cache_bypassed`, and
  `/health/deps` reports `inference: failed` so the outage pages. Semantic caching
  never fails a request.
- **Roles, not just models.** Two different cross-encoders back `rerank` and
  `relevance`, so requests are routed by role; an unpinned request could otherwise
  score relevance against the wrong model.
- **Score scale is preserved.** The contract returns normalized scores, but the
  gateway consumes `score_raw`/`logits` because thresholds were calibrated on raw
  cross-encoder logits.

### Semantic search and retention

| Variable                              | Default    | Why it matters                                                             |
| ------------------------------------- | ---------- | -------------------------------------------------------------------------- |
| `QDRANT_DENSE_SEARCH_HIGH_THRESHOLD`  | `0.98`     | Dense score at/above which the fast path serves immediately.               |
| `QDRANT_SPARSE_SEARCH_HIGH_THRESHOLD` | `0.33`     | Minimum RRF score to be reranked (Qdrant hybrid).                          |
| `QDRANT_SEARCH_LIMIT`                 | `10`       | Candidate pool for the RRF query.                                          |
| `PGVECTOR_DENSE_SEARCH_HIGH_THRESHOLD`| `0.98`     | pgvector equivalent of the dense fast-path cosine gate.                    |
| `PGVECTOR_SEMANTIC_MIN_SCORE`         | `0.33`     | pgvector dense-only candidate floor (used when hybrid is disabled).        |
| `PGVECTOR_HYBRID_ENABLED`             | `true`     | Enable Postgres-FTS lexical branches + RRF fusion on pgvector.             |
| `PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE`  | `0.016`    | Calibrated RRF candidate floor feeding the reranker (0.016 ≈ one top-rank branch at k=60). |
| `PGVECTOR_RRF_K`                      | `60`       | Reciprocal-rank fusion constant for pgvector dense+sparse branches.       |
| `PGVECTOR_SEARCH_LIMIT`               | `10`       | pgvector candidate pool per branch for semantic search.                    |
| `PGVECTOR_HNSW_M`, `PGVECTOR_HNSW_EF_CONSTRUCTION` | `16`, `64` | HNSW index parameters read by the migration.                  |
| `CACHE_CONFIDENCE_THRESHOLDS`         | per intent | JSON map of intent → `{high, moderate}` acceptance thresholds (0.85–0.98). |
| `INTENT_TTL_SECONDS`                  | per intent | JSON map of intent → TTL seconds.                                          |

`time_sensitivity >= 0.9` or intent `finance_market` is never cached.

**pgvector backend (opt-in).** Set `CACHE_BACKEND=pgvector` (and enable the
same `USE_QDRANT_*` layer flags or their `USE_PGVECTOR_*` equivalents). Run
Alembic as the owner/superuser so migration `f3b4c5d6e7f8` can
`CREATE EXTENSION vector` and create the `llm_cache_vectors` table; use a
pgvector-enabled Postgres image (the bundled compose files use
`pgvector/pgvector:pg17`). Phase 9.3 adds hybrid parity: migration
`b1c2d3e4f5a6` adds `sparse_document tsvector` with a GIN index and the
versioned tokenizer contract `pg-fts-simple-v1` (Postgres `simple` config).
`query_points_rrf` fuses dense cosine branches with Postgres FTS
`ts_rank_cd` branches via RRF (`PGVECTOR_RRF_K`, default `60`); the candidate
floor is `PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE`, not the dense cosine threshold.
The same `PYTHON_ENV`/`CACHE_MODE`/retention knobs apply. See
[`limitations.md`](limitations.md).

**pgvector backend (opt-in).** Set `CACHE_BACKEND=pgvector` (and enable the
same `USE_QDRANT_*` layer flags or their `USE_PGVECTOR_*` equivalents). Run
Alembic as the owner/superuser so migration `f3b4c5d6e7f8` can
`CREATE EXTENSION vector` and create the `llm_cache_vectors` table; use a
pgvector-enabled Postgres image (the bundled compose files use
`pgvector/pgvector:pg17`). Phase 9.3 adds hybrid parity: migration
`b1c2d3e4f5a6` adds `sparse_document tsvector` with a GIN index and the
versioned tokenizer contract `pg-fts-simple-v1` (Postgres `simple` config).
`query_points_rrf` fuses dense cosine branches with Postgres FTS
`ts_rank_cd` branches via RRF (`PGVECTOR_RRF_K`, default `60`); the candidate
floor is `PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE`, not the dense cosine threshold.
The same `PYTHON_ENV`/`CACHE_MODE`/retention knobs apply. See
[`limitations.md`](limitations.md).

### Zero-retention, PII scrubbing, and guardrails

| Variable                         | Default                                         | Why it matters                                                                             |
| -------------------------------- | ----------------------------------------------- | ------------------------------------------------------------------------------------------ |
| `PII_SCRUBBING_ENABLED`          | `false`                                         | Mask email, phone, Luhn-valid credit cards, SSN, and IBAN before caching or dispatch.      |
| `PII_SCRUBBING_ENTITIES`         | `email,phone,credit_card,ssn,iban`              | Comma-separated built-in entity detectors active when PII scrubbing is enabled.            |
| `GUARDRAILS_ENABLED`             | `false`                                         | Enable Stage 0 policy guardrails globally (`off`, `inject`, or `block` via `guardrails`).  |
| `GUARDRAILS_MODE`                | `inject`                                        | `block` aborts violations with HTTP 403 (`guardrail_blocked`); `inject` soft-steers.       |
| `GUARDRAILS_RULES_JSON`          | unset                                           | Optional JSON array of custom `{id, action, patterns, keywords, instruction, message, severity}` rules. |
| `GUARDRAILS_DEFAULT_INSTRUCTION` | `Follow safety and confidentiality policies...` | Fallback system-prompt instruction used when `inject` runs without a rule-specific policy. |

Value-aware retention (`api/app/modules/qdrant/retention_policy.py`) stretches
TTLs by `(1 + log10(1 + cost * 100)) * (1 + latency_ms / 1000)` up to
`CACHE_RETENTION_MAX_TTL_SECONDS` (30 days). The eviction sweep keeps expired
entries above `CACHE_RETENTION_PROTECT_THRESHOLD` (5.0) for
`CACHE_RETENTION_GRACE_PERIOD_SECONDS` (3 days), and evicts capacity overflow
lowest-value first up to `CACHE_RETENTION_MAX_POINTS` (`0` = disabled). Setting
`CACHE_RETENTION_ENABLED=false` restores the flat `expires_at < now` sweep. A
served hit bumps `hit_count` and `retention_value` out of band.

### Models and version tags

`EMBEDDING_MODEL_NAME` (`BAAI/bge-small-en-v1.5`) is the model the engine is
expected to serve _and_ the tag stored on every cached point; semantic search
filters on it, so a swap quarantines old vectors instead of mixing spaces.
`RERANKER_MODEL_NAME` declares the reranker whose raw score scale the confidence
thresholds were calibrated against — recalibrate with
`python -m app.scripts.calibrate_reranker` after any swap, or the gate becomes
always-reject or always-accept.

Version tags (`EMBEDDING_VERSION`, `SPARSE_EMBEDDING_VERSION`, `CACHE_KEY_VERSION`,
`PROMPT_VERSION`, `INTENT_PROMPT_VERSION`, `INTENT_CLASSIFIER_VERSION`,
`CORE_QUERY_EXTRACTOR_VERSION`, `RERANKER_VERSION`, `JUDGE_PROMPT_VERSION`, all
default `v1`) are stored in cache payloads and checked on lookup. Bump one to
invalidate or partition its slice of the cache.

`USE_RERANKER_MODEL`, `USE_RELEVANCE_MODEL`, `USE_NLI_MODEL` (all `true`) disable a
role: the call raises `InferenceUnavailable` instead of hitting the engine, and the
role drops out of the startup check.

### Observability and events

| Variable                                                                                      | Default | Why it matters                                                                                                                    |
| --------------------------------------------------------------------------------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `OTEL_ENABLED`                                                                                | `true`  | Instrumentation on; with `OTEL_EXPORTER_OTLP_ENDPOINT` unset it is a zero-overhead NoOp.                                          |
| `METRICS_ENABLED`                                                                             | `true`  | Mount Prometheus `GET /metrics` and enable metric recording. Initialization/render failures are logged and fail-open.              |
| `METRICS_QUEUE_DEPTH_ENABLED`                                                                 | `true`  | Allow the scrape path to probe `CELERY_BROKER_URL` Redis lists for `echogate_queue_depth{queue="celery"}` (0.5s timeout, fail-open). |
| `OTEL_EXPORTER_OTLP_ENDPOINT`                                                                 | empty   | Set to export spans (Langfuse, Datadog, Jaeger).                                                                                  |
| `TELEMETRY_ENABLED`                                                                           | `false` | Opt-in anonymous ping (version, generated instance id, deployment mode). Fail-open; never sends prompts, responses, keys, or IPs. |
| `EVENTS_ENABLED`                                                                              | `true`  | Kill switch for the webhook bus.                                                                                                  |
| `EVENTS_WEBHOOK_CACHE_MISS`, `..._QUOTA_EXCEEDED`, `..._PROVIDER_FAILURE`, `..._AUDIT_FAILED` | unset   | Per-event delivery URL. **No URL means the event is dropped before any dispatch work.**                                           |
| `EVENTS_WEBHOOK_SECRET`                                                                       | `""`    | HMAC-SHA256 secret. When set, deliveries carry `X-EchoGate-Signature: sha256=<hex>` over the raw body; unset leaves deliveries unsigned. |
| `EVENTS_WEBHOOK_MAX_ATTEMPTS`                                                                 | `4`     | Attempt budget per delivery (1–20), including the initial POST.                                                                   |
| `EVENTS_WEBHOOK_BACKOFF_BASE_SECONDS` / `..._BACKOFF_MAX_SECONDS`                             | `1` / `60` | Bounded exponential retry delay (`base * 2^n`, capped) with jitter.                                                             |
| `EVENTS_WEBHOOK_JITTER_RATIO`                                                                 | `0.5`   | Fraction of the delay randomized: actual wait is uniform in `[raw * (1 - ratio), raw]`.                                           |
| `EVENTS_WEBHOOK_TIMEOUT_SECONDS`                                                              | `5`     | Per-attempt HTTP timeout.                                                                                                         |

Event delivery is `POST {"type", "ts", "payload"}` through Celery when the broker is
online and a task/daemon thread otherwise. Deliveries include
`X-EchoGate-Delivery-Id` (stable across retries), `X-EchoGate-Timestamp` (Unix
seconds), and, when `EVENTS_WEBHOOK_SECRET` is set, `X-EchoGate-Signature`. Consumers
verify with `HMAC-SHA256(secret, raw_body)` (`app.core.events.verify_signature` also
supports a max-age replay check against the timestamp). Transient failures (HTTP
408/425/429/5xx and transport errors) retry with bounded exponential backoff + jitter;
other 4xx failures dead-letter immediately. Exhausted deliveries are stored in
`webhook_dead_letters` and inspectable at `GET /api/v1/admin/webhook-dead-letters/`
(`webhooks:read`). Payloads carry operational metadata only — never prompt or
response text — and credential-shaped keys are stripped recursively before delivery
and before dead-lettering. The `EVENTS_ENABLED` kill switch still drops everything.
A cloud overlay replaces the sink with `app.core.events.set_event_sink()`; see
`docs/EXTENSION_SEAMS.md`.

## Templated but not read by the app

`MIGRATION_DATABASE_URL` is consumed by Alembic's `env.py` / `alembic.ini`;
`DIRECT_URL` is the plain-Postgres form used by tooling; and
`INFERENCE_DOCKER_BASE_URL` / `OLLAMA_DOCKER_URL` are Compose interpolation keys for
container-to-container URLs. Conversely, the `ECHO_GATE_*` variables in
`api/app/scripts/` drive the load-test scripts rather than the gateway, so they are
documented in [DEVELOPMENT.md](DEVELOPMENT.md) instead of the template.

If you add an env var, add it to `api/app/core/config.py` and — when an operator sets
it — to `api/app/.env.example`, then run `python scripts/gen_env_docs.py`; CI fails
when `ENV_VARS.md` disagrees with the code.

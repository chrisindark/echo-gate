# Changelog

All notable changes to Echo Gate are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The public API surface is pinned by the OpenAPI snapshot contract test
(`tests/contract/test_openapi_snapshot.py`); breaking API changes are called out in the
changes' entry with a `[BREAKING]` marker.

## [Unreleased]

### Added

- Multi-organisation workspaces in the web console: organisation CRUD, scoped member management with invitations and `POST /api/v1/orgs/{org_id}/accept`, workspace switching across playground/conversations/analytics/traces/keys/BYOK, and org-provisioning on signup (email confirmation or OAuth) without cross-account intent leakage
- Unified local environment loading: `api/app/__init__.py` loads `api/app/.env.development` before submodules when `PYTHON_ENV=development` (no generic `.env` mixing); `dev.sh` defaults `PYTHON_ENV=development`; Docker Compose dev/prod load the same `.env.development` via `env_file` while overriding only container-network hostnames

- HTTP `HEAD` support on every `GET` route for uptime monitors (same status/headers including `Content-Length`, empty body) via the outer HEAD middleware
- Retired and deleted the interim dev-only `mcp-bridge/` directory; agentic MCP consumption will move to chain-mcp once its echo-gate contract/release lands (EG-8 follow-up)
- pgvector hybrid sparse parity (Phase 9.3): Postgres FTS `sparse_document tsvector` (versioned `pg-fts-simple-v1`, GIN index, migration `b1c2d3e4f5a6`) fused with dense branches via RRF (`PGVECTOR_RRF_K`) and calibrated `PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE`; `PGVECTOR_HYBRID_ENABLED=false` falls back to dense-only
- Prometheus observability: scrapeable `GET /metrics` with request/error counters, latency histograms, cache hit rate by layer, estimated cache time/cost saved, quota/bulkhead rejections, provider errors, circuit breaker state, and Celery queue depth; fail-open metrics initialization; Grafana dashboard; Helm `ServiceMonitor` and `PrometheusRule` alerts (5xx rate, breaker open, queue backlog, budget exhaustion)
- Explicit analytics "unpriced" bucket for `cost_known=false` usage: dashboard `unpriced` breakdown (requests, tokens, per-model), `kpis.unpriced_requests`/`unpriced_tokens`, model breakdown `cost_known`, cost-job persistence of `extra_metadata.cost_known`, and an unpriced-usage warning card in the analytics UI
- Per-tenant usage summary: `GET /api/v1/admin/tenants/usage` (`keys:read`) returns spend, tokens, requests, avg latency, cache-hit rate, and key health per tenant; `/admin/keys` now shows a range-selectable summary table alongside key create/list/rotate/revoke
- Analytics metadata group-by: `GET /api/v1/analytics/dashboard?group_by=app|agent|workflow|customer_id` returns `metadata_breakdown` with spend, tokens, avg latency, and cache-hit rate per tag value; standalone `GET /api/v1/analytics/group-by`; dashboard UI selector shows spend/latency split by bounded metadata tags (`app`, `agent`, `workflow`, `customer_id`)
- Webhook delivery hardening: HMAC-SHA256 `X-EchoGate-Signature` with delivery id + timestamp, bounded exponential retry with jitter, dead-letter persistence (`webhook_dead_letters`) with admin inspection (`GET /api/v1/admin/webhook-dead-letters/`, `webhooks:read`), and recursive prompt/credential stripping
- OpenAI-compatible `POST /v1/embeddings` and Cohere/Jina-compatible `POST /v1/rerank` (plus `/api/v1` aliases), served through `inference-platform/`, with auth, quota/metering, traces, and structured `503 inference_unavailable` on engine outage
- LLM-only minimal gateway profile: `CACHE_MODE=disabled` + `ENABLED_SURFACES` to run with no Redis/Qdrant/inference/Celery/web stack
- Supabase Auth integration (AuthProvider, login/signup, user API keys)
- `ALLOW_ANONYMOUS` request-time enforcement in `ApiKeyAuthGuard`

### Fixed

- Web: conversations route infinite re-render ("Maximum update depth exceeded") in `ConversationSidebar`
- Web: gateway error messages showing `[object Object]` (nested `detail` payloads)
- Minimal gateway: `ApiKeyAuthGuard` now honors `config.ALLOW_ANONYMOUS=false` (was ignored)

### Changed

- Cache/inference services are skipped entirely when `CACHE_MODE=disabled`
- Docs consolidated to cut duplication: the active work queue moved into `docs/ROADMAP.md` (removing `PRIORITIES.md`), the API reference now indexes operations from the OpenAPI snapshot instead of restating schemas, `docs/CONFIGURATION.md` documents the resolution rules and points at the annotated `.env.example` instead of restating every default, and `README.md` is a quick-start instead of a second setup guide
- Landed feature history and completed phases 0-4 moved to `docs/archive/ROADMAP_HISTORY.md`, leaving `docs/ROADMAP.md` as the open-work plan (~450 lines, down from ~1,080)
- Feature tracking consolidated into `docs/ROADMAP.md` as the single open-work queue: completed Phase 5/6 detail and the duplicated Landed section moved to `docs/archive/ROADMAP_HISTORY.md`, and the orphaned follow-ups (Phase 4 cloud-tier remainder, BYOK security review + KEK rotation, multi-region federation design) are now checkboxes there instead of scattered across the archive, ADRs, and limitations doc
- `docs/ENV_VARS.md` is now generated from the environment reads in `api/app/` by `scripts/gen_env_docs.py`, and CI fails when the table is stale
- CI now runs `scripts/check_doc_links.py`, which fails on broken internal markdown links and heading anchors
- Doc checks moved to their own stdlib-only `docs` CI job (no Poetry install), so docs-only PRs get feedback without waiting on the backend suite
- `api/app/.env.example` now covers every operator-settable variable (logging, `MAX_COMPLETION_TOKENS_CAP`, the `INFERENCE_CLASSIFY_URL` alias, `DEPLOYMENT_MODE`); two dead embedding keys removed, since embeddings are served by `inference-platform/`
- `docs/DEVELOPMENT.md` documents the three doc checks and how to fix each failure

## [v0.7.0] - 2026-12-23

### Added

- Add append-only admin audit trail recording every privileged action, with a scoped read endpoint
- Add opt-in pgvector dense-first cache backend (CACHE_BACKEND=pgvector) for self-hosters without Qdrant

## [v0.6.0] - 2026-12-15

### Added

- Add zero-retention mode, Stage 0 PII scrubber, guardrails, and admin per-tenant privacy & cache policies

## [v0.4.0] - 2026-11-18

### Added

- Preserve OpenAI image_url and Anthropic image/document content blocks in order across provider adapters, bypass semantic caching for non-text requests unless explicitly opted in, and expose the decision via X-Cache

### Fixed

- **[deps]** Bump OpenTelemetry to 1.45.2, stop shipping the shadcn CLI as a runtime dependency, and gate Node advisories through a documented exemption script

## [v0.3.0] - 2026-11-18

### Added

- Accept Authorization: Bearer as an alias for X-API-Key so OpenAI SDK clients work unchanged
- Add OpenAI- and Anthropic-compatible GET /v1/models and /api/v1/models model discovery
- Return OpenAI and Anthropic native error envelopes from the non-streaming completion endpoints
- Preserve Anthropic cache_control blocks and record/priced provider-native prompt cache tokens separately from the gateway cache

## [v0.2.0] - 2026-11-11

### Added

- **Anthropic Messages Protocol Adapter**:
  - Native Anthropic Messages API support mounted at `POST /api/v1/messages` and compatibility alias `POST /v1/messages` for Claude SDKs (Python/TypeScript), Cursor in Claude mode, and Claude Code.
  - Bidirectional payload normalization mapping Anthropic system/message blocks and tool definitions to Echo Gate's internal representations while preserving caching, quotas, and usage accounting.
  - Full streaming SSE translation matching Anthropic event stream schema (`message_start`, `content_block_start`, `content_block_delta`, `content_block_stop`, `message_delta`, `message_stop`) with cache hit replaying.
  - Pinned by OpenAPI snapshot contract test and covered by integration tests.
- **Per-Request Gateway Directives**:
  - Granular client-side control over caching and retry behavior via request body fields (`cache_enabled`, `cache_ttl`, `retries`) and headers (`X-EchoGate-Cache`, `X-EchoGate-Cache-TTL`, `X-EchoGate-Retries`).
  - Cache bypass / force-refresh mode (`cache_enabled: false` or `X-EchoGate-Cache: false|bypass`) setting response header `X-Cache: BYPASS`.
  - Custom TTL override (`cache_ttl`) in seconds across Redis and Qdrant cache stores.
  - Per-request provider retry count bounds (`retries`, 0–10) with full parity across OpenAI and Anthropic endpoints.
- **Natural Streaming Playback for Cache Hits**:
  - Realistic word and token chunking with micro-interval pacing (`STREAM_CACHE_PACING_DELAY_MS`, default 8ms; `STREAM_CACHE_WORDS_PER_CHUNK`, default 3) when replaying cached responses over SSE streams (`stream: true`).
  - Eliminates frontend UI flickering and enables smooth typewriter rendering without sacrificing character or newline fidelity.
  - Client opt-out via `X-EchoGate-Stream-Pacing: off|instant` or body fields `stream_pacing: false` and `stream_pacing_delay_ms: 0.0`. Fully backward-compatible with `X-Cache-Prefer: instant`.
- **Prompt Token Optimization Pipeline (Phases A, B, & C)**:
  - Opt-in pre-dispatch compression engine (`api/app/modules/prompt_optimization/`) reducing token footprint before semantic cache key generation and upstream LLM dispatch.
  - Lossless rule-based compression: excessive whitespace collapse with markdown code fence (``` and ~~~) and inline code protection; session turn deduplication (`session-dedup`) preserving atomic tool pairs and active prompt; and tool JSON array tabularization (`json-table`) into markdown pipe tables with strict size-reduction invariant.
  - Context window and headroom management: Conversation Context Reduction (`ccr`) retaining initial system prompt and recent $N$ turns while condensing (briefing marker) or dropping intermediate turns; dynamic headroom trimming (`headroom-trim`) against target model context limit minus completion tokens with safety buffer and `MODEL_CONTEXT_WINDOWS_JSON` lookup.
  - Phase C Lossy Compression: offloads heavy token pruning (`method="lexical"`) and sentence embedding centroid ranking (`method="extractive"`) to `inference-platform/` over HTTP via `POST /compress`, preserving zero in-process embeddings invariant in the gateway.
  - Telemetry response headers: `X-EchoGate-Prompt-Optimization: applied` and `X-EchoGate-Prompt-Savings: tokens=...,chars=...`. Request controls via body parameter `prompt_optimization` or headers `X-EchoGate-Prompt-Optimization` and `X-EchoGate-Prompt-Optimization-CCR-Turns`.
- **Changeset CLI & Pre-Commit SemVer Gate**:
  - Standalone changeset management CLI `scripts/changeset.py` (`add`, `status`, `check`, `bump`).
  - Enforces synchronized SemVer calculation across monorepo packages (`pyproject.toml`, `web/package.json`, `inference-platform/pyproject.toml`).
  - Pre-commit hook `check-changesets` ensuring changeset integrity on staged commits.
- **Stateful Multi-Turn Conversations API & Web Playground**:
  - Full CRUD lifecycle endpoints under `/api/v1/conversations`: create, get, list with pagination, update title (`PATCH /{conversation_id}`), and cascade delete (`DELETE /{conversation_id}`) with PostgreSQL Row-Level Security (RLS) isolation.
  - Conversational chat endpoint (`POST /api/v1/conversations/{conversation_id}/chat`): appends user message to thread history, executes completion via `LlmRouterService` with prompt optimization and caching, and atomically commits both user turn and assistant response.
  - Real-time streaming (`stream: true`) with SSE chunks (`ChatCompletionChunk`) and background completion accumulation for atomic thread persistence.
  - Multi-turn conversation sidebar in the Next.js 16 Web Playground (`web/`) with date grouping (Today, Yesterday, Previous 7 Days, Older), rename, delete, thread restoration (`?c=<id>`), expandable thinking / reasoning accordion, and real-time prompt savings telemetry.
- **Event bus / webhook sink**: the gateway now emits four typed events from
  background-task paths — `cache.miss` (a provider served a request that missed
  the cache), `quota.exceeded` (RPM/TPM/budget refusal), `provider.failure` (one
  per failed upstream attempt, `final` on the last), and `audit.failed` (a
  sampled cache audit found a non-equivalent entry, could not fetch ground
  truth, or raised). OSS default posts each type to its own
  `EVENTS_WEBHOOK_*` URL; an unset type is dropped before any dispatch work, so
  the default build behaves exactly as before. Delivery prefers Celery and
  otherwise runs on a task/daemon thread, so a slow webhook never adds latency,
  and delivery errors are logged and ignored. Payloads are operational metadata
  only (no prompt/response text) with credential-shaped keys stripped
  recursively. Cloud overlays replace the sink via
  `app.core.events.set_event_sink()`. Documented in `docs/CONFIGURATION.md` and
  `docs/EXTENSION_SEAMS.md`.

### Fixed & Improved

- **[deps] Security & CI Audits**: Upgrade Next.js to 16.4.6 to resolve critical RCE vulnerabilities (GHSA-673q-mjm6-r5xr, GHSA-2464-fhr4-w9xw), tighten CORS middleware with explicit origins, add non-root user to backend Dockerfile, and enforce unsuppressed vulnerability audits in CI.
- **[gateway] Async Qdrant Optimization**: Implement non-blocking async execution (`AsyncQdrantClient` and `asyncio.to_thread` fallbacks) for vector searches, upserts, and scroll operations to prevent event-loop blocking under high load. Modernized to SQLAlchemy 2.0 `DeclarativeBase` and Redis `aclose()`.
- **[gateway] Test Coverage Ratchet**: Boost backend test coverage to 85.81% (888 passing tests) and configure CI failure ratchet gate at 80%.

## [v0.1.0] - 2026-11-05

First tagged release. API surface pinned by the OpenAPI snapshot contract test
(`tests/contract/test_openapi_snapshot.py`); image published to GHCR as
`ghcr.io/chrisindark/echo-gate:v0.1.0` with `VERSION` stamped from the tag.
Version sources (gateway `pyproject.toml`, `web/package.json`,
`inference-platform/pyproject.toml`) validated in sync by
`scripts/check_versions.py`.

### Added

- **Instant cache delivery for streams**: `X-Cache-Prefer: instant` on a
  `stream: true` request returns a cache hit as one `ChatCompletionResponse`
  JSON body with `X-Cache: HIT`, instead of replaying synthesized SSE chunks.
  A miss still streams from the provider, with the already-failed lookups
  skipped. Hit counting, audit sampling, and usage/trace logging run as on the
  normal serving path.
- **Embedding migration flags**: `migrate_embeddings.py` accepts `--dry-run`,
  `--limit`, and `--min-retention-value` (seed expensive entries first), and
  `--source`/`--target` default from the new `QDRANT_COLLECTION_NAME` setting so
  a model swap is a config change plus restart. The coexistence runbook is in
  `docs/DEVELOPMENT.md`.
- **Pre-flight cost estimate endpoint**: `POST /api/v1/chat/estimate` counts
  prompt tokens with `tiktoken` (+4 per message, +3 reply priming, tool
  declarations included) and returns a cheapest-first cost matrix across every
  enabled model without calling a provider. A missing BPE encoding (offline
  engine) degrades to a 4-chars/token estimate that the response labels as
  `heuristic` instead of failing. `ESTIMATE_DEFAULT_COMPLETION_TOKENS` (256)
  supplies the completion length when `max_tokens` is omitted. Additive: new
  route and schemas only, OpenAPI snapshot regenerated.
- **Value-aware cache retention**: cache entries now record
  `provider_cost`, `latency_ms`, `token_count`, `hit_count`, and a
  `retention_value` score, so intent TTLs stretch for slow, expensive answers
  (up to `CACHE_RETENTION_MAX_TTL_SECONDS`) and the eviction sweep deletes
  cheap expired entries first while protecting valuable ones for a grace period
  (`CACHE_RETENTION_PROTECT_THRESHOLD`) and evicting capacity overflow
  lowest-value first (`CACHE_RETENTION_MAX_POINTS`). Curves live in
  `app/modules/qdrant/retention_policy.py`; set `CACHE_RETENTION_ENABLED=false`
  to restore the flat TTL sweep.
- **Shared inference platform (`INFERENCE_BASE_URL`)**: dense embeddings,
  reranking, relevance, and NLI are served over HTTP by `inference-platform/`
  instead of being loaded into every gateway process. One contract
  (`inference-platform/contract/INFERENCE_CONTRACT.md`) with two
  implementations: a native FastAPI server for laptops, and Infinity for GPU
  hosts. Requests route by **role** (`embed` / `rerank` / `relevance` / `nli`)
  so the two distinct cross-encoders cannot be confused for one another.
- **Strict startup verification**: `InferenceClient.verify()` runs at the end of
  startup and refuses to boot when no engine URL is set, an endpoint is
  unreachable, a required role is not loaded, or the engine's embedding
  dimension / model id disagrees with `INFERENCE_EMBEDDING_DIM` /
  `EMBEDDING_MODEL_NAME`. Previously a missing engine left the gateway serving
  every request with no cache while `/ready` stayed green.
- **`api/app/modules/inference/`**: `InferenceClient` — connection-pooled
  `httpx` client with role routing, retries for transient faults, and error
  classification (`InferenceUnavailable` vs `InferenceUnreachable` vs
  `InferenceRequestError` vs `InferenceConfigError`).
- **`inference-platform/`**: models lockfile with Hugging Face revisions,
  a drift-guard eval set, a latency bench, and a compose file for the Infinity
  deployment.
- **`sparse` role on the shared contract**: `POST /embeddings` accepts `sparse:
true` and returns BM25 `indices`/`values` for the same batch as the dense
  `data`, in one round trip — a hybrid consumer pays one hop, not two. `/health`
  reports every role's `kind` and, for sparse, the `fastembed` `backend` version,
  because the tokenizer build is part of the sparse vector space. A sparse
  failure returns the dense vectors plus `sparse_error` instead of failing the
  request. Echo Gate keeps BM25 local until its Qdrant collection is rebuilt; the
  role exists for doc-nexus and agent-forge.
- **`inference-platform/` is its own dependency root**: `pyproject.toml` +
  committed `uv.lock`, a `src/inference_platform/` package (`api`, `roles`,
  `schemas`, `settings`, `errors`), a console entry point, and a wire-contract
  test suite that runs without downloading weights. It replaces
  `dev/requirements.txt` and the single-file `dev/native_server.py`, so the
  directory can move to its own repository unchanged.
- **Zero-shot classification (`POST /classify`, `mode: "zero-shot"`)**: candidate
  labels become NLI hypotheses, so mail/document triage needs one small
  cross-encoder instead of a generative model. Each input returns independent
  per-label entailment probabilities (`scores`), a softmax across labels
  (`scores_normalized`) for single-choice ranking, and a pre-sorted `ranked` list.
  The label set, the `hypothesis_template`, and the pair budget are validated with
  structured `400`s. Documented honestly as a _ranking_: with noun labels the
  shipped NLI checkpoint separates topics well and intents poorly (the
  `hypotheses` entry below is the fix for that).
- **A dedicated `zero-shot` role, and a model set sized for the machine it runs
  on.** Zero-shot mode now prefers its own binary entailment checkpoint
  (`ModernBERT-base-zeroshot-v2.0`) and falls back to `nli` on engines that lack
  one; responses name the answering `role` and `model`. Every role's default was
  replaced with a checkpoint that is genuinely better at its job on this machine:
  `embed` `all-MiniLM-L6-v2` → `bge-small-en-v1.5` (paraphrase 0.62 → 0.85 at the
  same 384 dims, so the Qdrant schema survives), `rerank` `bge-reranker-base` →
  `gte-reranker-modernbert-base` (1.08 GB → 598 MB, and the only candidate that
  separates short query↔prompt pairs on the raw-logit scale the confidence gate
  uses), `nli` `nli-deberta-v3-small` → `nli-MiniLM2-L6-H768` (552 MB → 316 MB,
  same verdicts, 2× faster). The five dense/cross-encoder roles now total
  **1419 MB instead of 1809 MB**, and a live paraphrase moved from a 0.05
  composite rerank score (outside the calibrated band) to 0.91 (inside it). The
  production upgrade for every role is recorded as a comment in
  `inference-platform/models.lock.yaml` and as a release checklist in
  `docs/ROADMAP.md`.
- **The native server is deployable off the laptop**: a CPU-only `Dockerfile`
  (torch pinned to the PyTorch CPU index — the PyPI wheel drags the whole CUDA
  runtime into the image on Linux), `deploy/compose/inference-native.yml`, and a
  Helm chart in `deploy/helm/inference-platform` with readiness on `/health`, TCP
  liveness (so a permanently unloaded role is "unready", not a restart loop),
  optional model-cache PVC with a prefetch init container, and an
  `inference-platform-prefetch` command that fills a cache without serving.
- **`hypotheses` on `/classify`: verbatim assertions instead of one template.**
  Zero-shot's real weakness is the _question_, not the checkpoint: with noun
  labels the shipped model ranks a phishing email "account notice" at 0.983
  ("phishing" 0.016), because the message genuinely is notice-shaped. Callers can
  now send `hypotheses` (label → assertions, each scored by entailment, label
  scored by `max`) so the label stays the key in `scores`, and `best_hypothesis`
  names the phrasing that won. Measured on the shipped model over six texts:
  noun labels 5/6, abstract judgements 4/6 (scores collapse to ~0), behaviour
  claims 5/6 (two labels true at once), behaviour claims with mutually exclusive
  labels **6/6 with every margin ≥ 0.93**. `evals/check.py` gained a
  `zero-shot-intent` group pinning that, and the contract documents the recipe
  and the abstain threshold. Additive: `hypothesis_template` requests are
  byte-identical, and an engine that predates the field skips the new eval group.

### Changed

- **`inference-platform/` packaging**: `dev/requirements.txt` and
  `dev/native_server.py` are gone; the server is the installed
  `inference_platform` package and `dev/serve.sh` runs
  `uv run --frozen inference-platform`. `dev.sh`, `docs/DEVELOPMENT.md`, and
  `AGENTS.md` use `uv sync` / `uv run` instead of
  `python3.11 -m venv` + `pip install -r`.

- **The in-process model path is gone, not just optional.** `EmbeddingService`
  and `CrossEncoderService` hold only an `InferenceClient`; the Ollama embedding
  mode, the lazy `sentence-transformers` imports, and the `local-models` extra
  were deleted along with `--build-arg INSTALL_LOCAL_MODELS`. `poetry.lock` loses
  ~1,270 lines. `USE_RERANKER_MODEL` / `USE_RELEVANCE_MODEL` / `USE_NLI_MODEL`
  survive as per-role toggles (a disabled role raises instead of calling the
  engine).
- **A dead engine now pages instead of hiding**: `check_inference` is part of
  `GET /api/v1/health/deps` (`"inference": "failed"`, overall `degraded`) while
  `/ready` still gates on Postgres alone, since the gateway can still answer
  from the provider.
- **Model calls across the HTTP boundary are fail-open at runtime**: an
  unreachable inference engine degrades the request to the provider and reports
  `cache_bypassed` (log reason `inference_unavailable`) instead of raising. A
  refused connection fails fast in ~1-3ms rather than spending the latency
  budget on retry backoff.
- **`JudgeService` awaits the cross-encoder async variants** instead of blocking
  the event loop.
- Measured parity with the previous in-process models is float-exact (max abs
  diff ~5e-7 for rerank, relevance, and NLI logits; cosine 1.0 for embeddings).
- `scripts/calibrate_reranker.py` scores through `CrossEncoderService` against
  the engine, so calibration and production use the same model and request path.

- **Gateway image diet**: `sentence-transformers`, `transformers`, and `torch`
  are no longer dependencies, and the Dockerfile is multi-stage, so poetry and
  its wheel cache stay out of the runtime image. Measured: **0.71GB** vs
  **9.4GB** for the pre-removal build with in-process models (CUDA libraries
  alone were 3.3GB of the ~5.2GB it added) vs 1.04GB for the single-stage
  predecessor. Bytecode is precompiled, which costs ~0.1GB and halves cold import
  (2.4s → 1.17s).
  The image now also sets `PROJECT_NAME`, which `FastAPI` requires at import
  time, and pins `BM25_MODEL_PATH` so sparse BM25 resolves deterministically
  offline.
- `FASTEMBED_CACHE_PATH` and `BM25_LOCAL_FILES_ONLY` for controlling where the
  BM25 ONNX artifact lives and whether runtime may download it.

### Fixed

- **Semantic cache writes and searches raised `AttributeError`.** Removing the
  in-process model path deleted `EmbeddingService.model_name`, but the router
  still read it to build the Qdrant `embedding_model` payload field and filter.
  It is now a property sourced from `INFERENCE_EMBED_MODEL` /
  `EMBEDDING_MODEL_NAME`, which `InferenceClient.verify()` already keeps in sync
  with the engine.
- **`scripts/migrate_embeddings.py` could not migrate anything.** It hardcoded
  `EMBEDDING_DIM = 768` (the engine emits 384) and aimed at a collection schema
  the gateway no longer writes (`intent_embedding` / `response_embedding`), then
  built a fresh `EmbeddingService` per text through a stale Ollama/nomic path. It
  is now a re-embed migration: it derives the dimension from the engine, creates
  the target through `LlmCacheCollectionService` so the schema cannot drift,
  batch-embeds each dense field, copies the BM25 sparse vectors unchanged (they
  are tokenizer-coupled, not model-coupled), and rewrites
  `embedding_model`/`embedding_version` on each payload. Dry-run by default.
- **The LLM judge could never run.** `judge_service.py` built its
  `ChatCompletionRequest` without `service_name`, so the schema validated
  `LLM_JUDGE_MODEL` (`gemini-3.5-flash-lite`) against the default `"ollama"`
  allow-list and raised `ValidationError` on every call. The shadow pipeline
  swallowed it, recorded `is_equivalent = None` for every evaluation, and could
  never establish equivalence. Both judge requests now pass
  `config.LLM_JUDGE_SERVICE`.
- **BM25 could not be pre-baked into a container.** `fastembed` keeps two caches:
  `cache_folder` (Hugging Face) and `cache_dir` (the extracted model the library
  actually reads). `EmbeddingService` passed only the former, so the artifact
  landed in a temp directory that is empty on every container start — the first
  image built this way failed offline. `cache_dir` is now explicit
  (`FASTEMBED_CACHE_PATH`, defaulting to `<HF_HOME>/fastembed`), the image stages
  the model and pins `BM25_MODEL_PATH`, and a test covers the regression.
- The pre-existing `Dockerfile` could never build: it pinned `poetry==1.8.3`
  while `poetry.lock` is `lock-version = "2.1"`, which Poetry 1.x cannot read.
- **Relevance scoring could silently use the reranker model** when the
  inference request named no model: both roles share `/rerank`, so the engine
  fell back to its default. Role routing fixes this and a regression test
  covers it.

- **Shadow cache pipeline (`CACHE_MODE`)**: new `disabled | shadow | active`
  mode. `shadow` answers every request from the provider and replays the full
  cache pipeline out of band — Redis exact → Qdrant exact → dense fast path →
  hybrid RRF + intent + cross-encoder rerank → confidence gate — recording what
  would have happened and warming the Redis/Qdrant corpus for activation.
  When `CACHE_MODE` is unset it is derived from the legacy `USE_*` flags, so
  existing deployments keep their behaviour.
- **`shadow_cache_evaluations` table** (Alembic `d4e5f6a7b8c9`, tenant RLS):
  would-be hit, match type, score inputs, both response texts, judge
  equivalence, intent, entities, latency breakdown, and projected latency
  saving per evaluation.
- **Shadow read API**: `GET /api/v1/shadow-cache/summary` (readiness status with
  reasons, hit/equivalence rates, match-type and per-model breakdowns) and
  `GET /api/v1/shadow-cache/evaluations` (paginated drill-down). Additive to the
  OpenAPI contract.
- **Judge equivalence check**: `JudgeService.evaluate_equivalence` compares a
  matched cached answer with the fresh one and returns
  `True`/`False`/`None`.
- **Analytics UI**: "Cache Readiness — Shadow Pipeline" section with would-be hit
  rate, judge equivalence, projected latency savings, match-type breakdown,
  readiness reasons, and per-model hit rates.
- **Configuration**: `SHADOW_SAMPLE_RATE`, `SHADOW_JUDGE_ENABLED`,
  `SHADOW_READINESS_MIN_EVALUATIONS`, `SHADOW_READINESS_MIN_HIT_RATE`,
  `SHADOW_READINESS_MIN_EQUIVALENCE_RATE`.

## [0.1.0] - 2026-10-21

Pre-release snapshot of the feature set; API surface locked via
`tests/contract/snapshots/openapi.json`.

### Added

- **Gateway core**: OpenAI-compatible `POST /api/v1/chat/completions` with
  provider routing across Gemini (`google-genai`), OpenAI, Groq, OpenRouter,
  Ollama, Claude, and a mock provider; retry and primary→fallback provider
  switchover on both blocking and streaming paths; tool-call passthrough.
- **Streaming**: SSE responses with OpenAI-style chunks across providers,
  guarded in-memory accumulation, fallback switchover before/after the first
  chunk, cache-hit SSE playback, and background cache writes only on clean
  completion.
- **Multi-level semantic cache pipeline**: Redis exact → Qdrant exact →
  Qdrant semantic (dense fast-path, else hybrid dense/RRF fusion → intent
  classification → cross-encoder rerank → confidence gate); tenant/model/
  provider-sensitive keying; privacy-aware cache-scope widening; time-
  sensitive and finance-market prompts are never cached.
- **Multi-tenancy**: Postgres RLS with a non-owner app role, transaction-local
  tenant/user/system contexts, fail-closed defaults; `X-API-Key` as the sole
  identity credential; scoped `X-Admin-Key` admin surface with keys minted
  only by `app/scripts/create_admin_key.py`.
- **Quotas and rate limiting**: per-caller Redis RPM/TPM counters, monetary
  budget checks, rule-driven limits via admin CRUD, and hashed per-caller
  anonymous isolation.
- **Conversations**: mounted `/api/v1/conversations` routes (create, list,
  detail, chat-with-history) over RLS-scoped tables.
- **Background jobs**: Celery worker + beat (usage-cost backfill, pending-
  request evaluation, expired vector cleanup); background cache writes and
  trace/usage logging in-request.
- **Observability**: health/liveness/readiness/worker probes, non-gating
  `/health/deps`, structured logs with correlation IDs and per-stage latency
  fields, `X-Cache` header, traces and analytics endpoints,
  OpenAPI snapshot contract test.
- **UI** (`ui/`): chat playground, traces table + latency-waterfall detail,
  analytics dashboard, admin quota management, configurable backend URL.
- **Docs**: deep-reference tree in `docs/` and `docs/ROADMAP.md` as the plan
  of record.
- **Licensing**: AGPL-3.0; see `LICENSE` and `NOTICE`.

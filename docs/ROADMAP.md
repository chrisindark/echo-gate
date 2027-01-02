# Echo Gate Roadmap

This document is the **single tracking queue** for Echo Gate: the only place
with open feature work. It absorbs the former `plans.md`,
`evaluation_pipeline_plans.md`, and `PRIORITIES.md` (all retired), and every
other doc that records decisions or designs links its follow-ups back here
instead of tracking them itself. It has three parts:

- **Active queue** — what is open right now and the rules for working on it.
- **Delivered history** — the shipped feature record and completed phases
  (0–6), kept in [`archive/ROADMAP_HISTORY.md`](archive/ROADMAP_HISTORY.md);
  this page carries no completed-work detail.
- **Planned** — approved architectural work still open, in suggested development
  order.

Not feature tracking (kept elsewhere on purpose): decisions in
[`adr/`](adr/README.md), designs such as
[`MULTI_REGION_CACHE_FEDERATION.md`](MULTI_REGION_CACHE_FEDERATION.md),
dependency gaps in [`limitations.md`](limitations.md) §3 (monitored by
`scripts/audit_python.py` / `scripts/audit_node.py`), and releases in
`.changesets/` + [`CHANGELOG.md`](../CHANGELOG.md).

An intentional decision (2026-10-19): **Echo Gate will not ship its own MCP
endpoint.** The agentic/IDE surface will be provided by an external,
contract-driven MCP server project instead. This removes the former "MCP
Server" plan section; revisit natively only if that project cannot cover the
use case.

Retired (2026-12-24): the interim local-only FastMCP bridge in `mcp-bridge/`
has been deleted. Echo Gate continues not to ship its own MCP endpoint; the
agentic/IDE surface will be consumed through `chain-mcp` once its curated
`echo-gate` OpenAPI contract/bundle development and release land (CO-2 / EG-8
follow-up). No in-repo MCP endpoint is planned unless that project cannot cover
the use case.

Adopted capabilities that already exist are recorded in the
[delivery archive](archive/ROADMAP_HISTORY.md#landed); everything below is open
or future work. If it has a checkbox anywhere else, it is wrong — move it here.

---

## Active queue

One row per phase, in working order. The detail for every item lives in its phase
section below; this table exists so a reader knows where to start without reading
the whole document.

| Phase                               | State                                                                                        | Start here                                                                          |
| ----------------------------------- | -------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| 0 — OSS launch hygiene              | ✅ complete                                                                                  | —                                                                                   |
| 1 — Provider resilience             | ✅ complete                                                                                  | —                                                                                   |
| 1.5 — Shadow cache pipeline         | ✅ complete                                                                                  | —                                                                                   |
| 2 — Cache-quality loop              | ✅ complete                                                                                  | —                                                                                   |
| 3 — Serving performance             | ✅ complete                                                                                  | —                                                                                   |
| 4 — Open-core & commercialization   | Seams landed; portal/metering remainder is cloud-tier work outside this repo (tracked below) | [Phase 4 remainder](#phase-4-remainder--cloud-tier-follow-ups-outside-the-oss-repo) |
| 5 — Gateway evolution               | ✅ complete                                                                                  | —                                                                                   |
| 6 — Interop & SDK parity            | ✅ complete (2026-11-18)                                                                     | —                                                                                   |
| 7 — SaaS operations & compliance    | ✅ implemented — 7.1 through 7.6 landed (2026-12-24)                                 | [Phase 7](#phase-7--saas-operations--compliance)                                    |
| 8 — Data plane & commercial surface | ✅ implemented — 8.1 through 8.6 landed (2026-12-24)                                         | [Phase 8](#phase-8--data-plane--commercial-surface)                                 |
| 9 — Cache backend portability       | ✅ dense + hybrid FTS/RRF parity landed (2026-12-24)                                       | [Phase 9](#phase-9--cache-backend-portability-pgvector-dense--hybrid)                 |
| — Multi-region cache federation     | ⏸ design only, not scheduled (no phase; see Cross-cutting)                                   | [Cross-cutting](#cross-cutting-independent-of-phase)                                |
| — OSS free-tier / single-instance   | ⬜ open (P0–P2, see backlog below)                                                            | [OSS free-tier backlog](#oss-free-tier--single-instance-hardening)                 |

**Rules:**

1. Work top to bottom. Implement one item, or one clearly bounded slice, at a time.
2. Preserve the non-negotiable invariants: fail-open caching, non-owner Postgres
   role for RLS, and no in-process embeddings (`AGENTS.md`).
3. Every route or schema change updates and verifies
   `tests/contract/test_openapi_snapshot.py`.
4. This file is the only open-work queue. New work gets a checkbox here first;
   ADR/design/limitations docs record decisions and link their follow-ups here,
   never the reverse. When an item lands, tick it here and move completed-phase
   detail to [`archive/ROADMAP_HISTORY.md`](archive/ROADMAP_HISTORY.md).

**Baseline quality gate:**
`poetry run python -m compileall api/app &&
poetry run pytest tests/contract/test_openapi_snapshot.py && poetry run pytest tests/`.

**Explicitly out of scope for the OSS repo:** OpenAI Responses API, Batch API,
audio/image generation, an in-repo MCP endpoint, SSO/SCIM, the hosted portal,
and Stripe metering (the last three are cloud-tier work, still tracked under
[Phase 4 remainder](#phase-4-remainder--cloud-tier-follow-ups-outside-the-oss-repo)
below). Zero-retention, PII redaction, and soft-steering guardrails are complete
under Phase 5 (archived), not duplicated here.

---

## Delivered history

The shipped feature record ([Landed](archive/ROADMAP_HISTORY.md#landed)) and
the completed phases now live in
[`archive/ROADMAP_HISTORY.md`](archive/ROADMAP_HISTORY.md) — phases 0–4
(archived 2026-11-26) and
[Phase 5](archive/ROADMAP_HISTORY.md#phase-5--gateway-evolution-protocol-expansion-optimization--governance)
and
[Phase 6](archive/ROADMAP_HISTORY.md#phase-6--interop--sdk-drop-in-parity)
(archived 2026-12-15). Their headings are unchanged, so old `ROADMAP.md#...`
links to those sections resolve in the archive file. This page carries only
what is open or planned.

---

## Planned

Suggested development order. Earlier phases keep the core product safe and
reviewable; later phases add the commercial surface. Every phase is
independently shippable and checkable.

Phases 0 through 6 are complete and archived; the plan below starts at the
first phase with open or planned work.

### Phase 7 — SaaS operations & compliance

**Status: ✅ implemented (2026-12-24; 7.1 through 7.6 landed).** What a shared, multi-tenant
deployment needs before an operator will run customer traffic on it. These are
operational capabilities, not cache features, and they must stay fail-open: no
new 5xx path may be introduced by metrics, audit, retention, or delivery code.

- [x] **1. Prometheus metrics + shipped dashboards** — add a scrapeable
      `/metrics` endpoint (or OTel metrics exporter) covering request rate, error
      rate, latency histograms, cache hit rate by layer, estimated time/cost saved,
      quota rejections, provider errors, circuit-breaker state, and worker queue
      depth. Ship a Grafana dashboard, a Helm `ServiceMonitor`, and `PrometheusRule`
      alerts (error rate, breaker open, queue lag, budget exhaustion). Acceptance:
      scrape works locally; the chart renders with monitoring enabled; metrics
      initialization failure is logged and never blocks startup.
      **Implemented 2026-12-24:** `api/app/core/metrics.py` exposes
      `echogate_http_{requests,errors}_total`,
      `echogate_http_request_duration_seconds`, cache per-layer
      requests/hit-rate/time-saved/cost-saved, quota rejections, provider errors,
      circuit breaker state, and queue depth through `GET /metrics`
      (`METRICS_ENABLED`); instrumentation is wired into the request middleware,
      serving cache, quota/bulkhead guards, breaker registry, and gateway logging;
      init/scrape failures are fail-open. Shipped
      `deploy/observability/grafana/echo-gate-dashboard.json`, Helm
      `ServiceMonitor` + `PrometheusRule` templates/values, and alert rules for
      5xx rate, breaker open, queue backlog, and budget exhaustion.
- [x] **2. Log/data retention and tenant erasure** — configurable retention for
      `gateway_requests`, `llm_usage`, `shadow_cache_evaluations`, and
      `cache_evaluations`, run by a Celery beat sweep under the system RLS context.
      Add admin-scoped tenant export and erasure endpoints that remove DB rows and
      the tenant's Redis/Qdrant cache entries, with a dry-run mode. Acceptance:
      expired rows are deleted on schedule; erasure removes DB and cache data;
      export is RLS-scoped and never returns another tenant's rows.
      **Implemented (2026-12-16):** config-driven
      per-table retention (`RETENTION_*_DAYS`, disabled by default), Celery beat
      `run_retention_sweep` (daily) + admin `POST /api/v1/admin/retention/sweep`
      (`retention:write`, dry-run default). Tenant admin endpoints:
      `POST /api/v1/admin/tenants/{tenant_id}/export` (`retention:read`, RLS-scoped
      export of tenant DB rows; sensitive key/ciphertext fields omitted) and
      `POST /api/v1/admin/tenants/{tenant_id}/erase` (`retention:write`, dry-run
      default, `confirm=true` required for real erase). Erasure removes tenant rows
      from gateway/usage/shadow/cache-audit/conversation/message/provider-credential/
      api-key/quota/policy tables under tenant RLS context and purges tenant Qdrant
      cache points + matching Redis exact-hash keys (best-effort, errors reported).
- [x] **3. Admin audit trail** — append-only `admin_audit_log` table (actor admin
      key id, action, target, request id, timestamp) written by every privileged
      route: key mint/rotate/revoke, quota CRUD, cache evict/warmup, retention, and
      erasure. Admin read endpoint with filters. Acceptance: no prompt/response
      text or secret material is stored; every privileged route writes exactly one
      row; migration and tests included.
      **Implemented 2026-12-15** — `AdminAuditMiddleware` (pure ASGI, fail-open)
      writes one row after every successful (2xx) non-GET request that passed
      `AdminApiKeyGuard`, so existing and future admin routes are covered by
      construction; retention/erasure endpoints (item 2) will be audited the
      same way when they land. Append-only is enforced by privilege (app role
      granted SELECT/INSERT only) plus a permissive RLS policy on the global
      table. Read endpoint `GET /api/v1/admin/audit-log/` requires the new
      `audit:read` scope and is mounted under the `admin` surface
      (`ENABLED_SURFACES` lists containing `admin` or `all`).
- [x] **4. Per-tenant fairness** — add `max_concurrency` to quota rules and a
      per-tenant semaphore alongside the existing global/provider bulkheads.
      Preserve fail-open semantics: a tenant cap sheds with `429`, never blocks
      other tenants or strands a half-open circuit-breaker permit. Acceptance: one
      tenant cannot exhaust `GLOBAL_MAX_CONCURRENCY`; permits are released on
      success, failure, fallback, shed, and stream cancellation.
      **Implemented (2026-12-17):** `max_concurrency` quota rules (migration
      `e1f2a3b4c5d6`), per-tenant semaphore in `BulkheadManager`, router passes
      tenant id + cap to `acquire()`, permits released on success/failure/fallback/
      shed/cancel, tenant cap sheds with `429` (hardened in `a384be3`).
- [x] **5. Webhook delivery hardening** — sign deliveries with HMAC-SHA256
      (`X-EchoGate-Signature`, delivery id, timestamp), add bounded exponential
      retries with jitter, and persist exhausted deliveries in a dead-letter
      table/queue. Existing "unset URL = dropped before dispatch" and the
      `EVENTS_ENABLED` kill switch stay unchanged. Acceptance: consumers can verify
      signatures; transient failures retry; exhausted deliveries are inspectable;
      no prompt text or credential keys enter the payload.
      **Implemented 2026-12-24:** `WebhookEventSink` signs the raw body with
      HMAC-SHA256 (`sha256=<hex>`) when `EVENTS_WEBHOOK_SECRET` is set, sends
      stable `X-EchoGate-Delivery-Id` + `X-EchoGate-Timestamp`, retries
      transient failures with bounded exponential backoff + jitter, and writes
      exhausted/permanent failures to `webhook_dead_letters` (migration
      `a9b8c7d6e5f4`). Admin inspection at
      `GET /api/v1/admin/webhook-dead-letters/` (`webhooks:read`). Sanitization
      strips prompt/response fields and credential keys before delivery and
      dead-lettering; `EVENTS_ENABLED` remains the kill switch.
- [x] **6. Idempotency keys** — accept `Idempotency-Key` on completions and
      messages and replay the stored response for the same tenant + key + request
      hash, preventing double billing and duplicate traces on client retries.
      Define and document streaming behavior (bounded buffer replay or an explicit
      rejection). Acceptance: a retried request returns the same body and does not
      double-count usage; the same key with a different body returns `409`; expired
      keys fall through to normal processing.
      **Implemented (2026-12-16):** Redis-backed non-streaming replay for
      `/api/v1/chat/completions` and `/api/v1/messages` (and `/v1/messages` alias)
      via `IdempotencyMiddleware` (`Idempotency-Key`, `X-EchoGate-Idempotency-Replay: true`
      on replay). Same key + different body => `409`; in-progress duplicate => `409`.
      Streaming + idempotency key => explicit `400` (no buffered replay yet).
      Fail-open when Redis unavailable (request proceeds, no idempotency guarantee).

---

### Phase 8 — Data plane & commercial surface

**Status: ✅ implemented (2026-12-24; 8.1 through 8.6 landed).** Expands what the gateway sells and
what a SaaS builder can do without standing up a second service. Every item
reuses the existing auth, quota, metering, RLS, and observability layers.

- [x] **1. OpenAI-compatible `/v1/embeddings` and Cohere/Jina-compatible
      `/v1/rerank`** — serve through `inference-platform/` over HTTP, preserving the
      no-in-process-ML invariant, with standard auth, quota, metering, and trace
      logging. Unlike cache lookups, these are primary capabilities: an inference
      outage returns a structured `503`, not a fail-open fallback. Acceptance:
      OpenAI SDK embeddings and a standard rerank client both work; quota is
      consumed; snapshot contract updated; docs state the failure semantics.
      **Implemented 2026-12-24:** `api/app/modules/data_plane/` mounts
      `/v1/embeddings` and `/v1/rerank` plus `/api/v1` aliases; successful calls
      record quota (provider `inference`), usage, and `EMBEDDINGS`/`RERANK`
      traces; outage returns OpenAI-shaped `503 inference_unavailable` with
      `Retry-After`; contract snapshot and docs updated.
- [x] **2. Per-tenant BYOK provider credentials** — let a tenant store its own
      provider keys (envelope-encrypted at rest with a master key/KMS, tenant-scoped
      lookup before the env fallback, rotation via admin, never logged or emitted in
      events/traces). Acceptance: tenant A's key is never used for tenant B; the
      platform env credential is used only when the tenant has **no** credential for
      that provider (a present-but-unusable BYOK credential fails closed, never
      silently falls back); rotation is audited; a compromised key can be revoked
      without a redeploy.
      **Implemented 2026-11-30; security review closed 2026-12-17 and KEK rewrap
      tooling landed** — see [`docs/adr/0005-byok-provider-credentials.md`](adr/0005-byok-provider-credentials.md)
      for the threat model, schema, delivery slices, and residual risks, and
      [`docs/BYOK.md`](BYOK.md) for operator guidance. Decisions
      already locked: separate `provider_credentials` resource (never reuse
      `api_keys`); AES-256-GCM with the KEK outside the DB and `AAD` binding
      tenant/provider/row; per-call credential passing (never mutate the provider
      singleton); **fail closed with no silent env fallback**; credential-scoped
      breakers; platform quota skipped but metering kept (`billed=false`); cache key
      unchanged (already tenant-scoped). Security review required before slice 1.
      Residual follow-ups (tracked here, not in ADR 0005):
      - [x] **Security review before production enablement** — threat model and
        residual risks are in ADR 0005 §Known limitations; the review is in
        [BYOK security review](security/byok-security-review.md) and is closed
        (signed off 2026-12-17); KEK rewrap tooling landed 2026-12-17 (below).
      - [x] **KEK rotation / rewrap tooling** *(2026-12-17)* — multi-version KEK
        support (`BYOK_MASTER_KEY_V{n}`), `rewrap_secret` / `rewrap_all`, and admin
        `POST /api/v1/admin/provider-credentials/kek/rewrap` (`byok:admin`, RLS
        hardened in `1247022`). Active-write selection still uses the compile-time
        `KEY_VERSION`; per-credential DEKs and HSM/KMS abstraction remain the
        documented upgrade path.

- [x] **3. Per-tenant model allowlists and plan gating** — resolve an effective
      model set per tenant/key, enforce it in `/chat/completions`, `/messages`, and
      `/v1/models`, and return `403` with the allowed set on violation. Acceptance:
      a plan cannot call a gated model through any surface; aliases resolve within
      the allowed set.
      **Implemented (2026-12-17):** `tenant_model_allowlist` table + migration
      `d1e2f3a4b5c6`, service and admin CRUD under `/api/v1/admin/tenant-models`,
      enforcement on `/chat/completions` and `/messages` (`403` with the allowed
      set; aliases resolve within the allowed set), and `/v1/models` filtered to the
      tenant's effective set.
- [x] **4. Usage attribution metadata** — accept a bounded `metadata` object
      (customer id, feature, environment) on requests, persist it on traces and
      usage, and expose group-by aggregation in analytics. It must not affect cache
      keys or be interpreted as identity. Acceptance: dashboard can group spend by
      tag; metadata size is bounded; no free-form prompt text is accepted.
      **Implemented 2026-12-24:** bounded `metadata` (max 16 keys, 4 KiB) on
      `/chat/completions`, `/messages`, and the data-plane endpoints, persisted
      with `request_id` / `trace_id` on `gateway_requests` and `llm_usage_logs`
      (migration `f2a3b4c5d6e7`); analytics dashboard accepts
      `?group_by=app|agent|workflow|customer_id` and returns
      `metadata_breakdown` (spend from usage, avg latency from traces,
      cache-hit rate, unattributed bucket); standalone
      `GET /api/v1/analytics/group-by`; dashboard UI selector renders spend and
      latency split per tag.
- [x] **5. Keys and tenant management UI** — pages built on the existing admin
      API for key create/list/rotate/revoke and per-tenant usage summary. Acceptance:
      plaintext is shown exactly once; scopes are enforced server-side; the UI never
      stores keys in browser storage.
      **Implemented 2026-12-24:** `/admin/keys` console supports key
      create/list/rotate/revoke with `X-Admin-Key`, server-enforced scopes, and
      one-time plaintext display (React state only, never localStorage). Added
      `GET /api/v1/admin/tenants/usage` (`keys:read`) and a per-tenant usage
      summary panel (requests, spend, tokens, avg latency, cache-hit rate,
      active/total keys, last activity) with 24h/7d/30d range switching.
- [x] **6. Pricing catalog correctness** — move pricing out of the hardcoded
      `PRICING_CONFIG` dict into a config/DB-backed catalog with cached read/write
      rates, and mark unpriced models as `cost_known=false` instead of silently
      pricing them at `$0` (several providers currently default to zero). Acceptance:
      analytics shows an "unpriced" bucket; cached-token costs are correct; a model
      can be re-priced without a code change.
      **Implemented 2026-12-24:** pricing loads from
      `api/app/core/pricing_catalog.json` with provider aliases and cached
      read/write token multipliers; `get_model_price_info` returns `cost_known`
      (surfaced on `/v1/models`), the cost job persists `extra_metadata.cost_known`,
      and `reload_pricing_catalog()` reloads without a code change. Analytics
      dashboard now includes an explicit `unpriced` bucket (`requests`,
      `total_tokens`, per-model rows) plus `kpis.unpriced_requests` /
      `unpriced_tokens`, model breakdown `cost_known`, and a warning card in the
      UI instead of silently totaling unpriced usage as $0.

**Explicitly deferred from Phases 6–8:** OpenAI Responses API, Batch API,
audio/image generation, and an in-repo MCP endpoint (the external MCP server
decision stands). SSO/SCIM, the hosted portal, and Stripe metering remain
cloud-tier Phase 4 work (tracked under Phase 4 remainder below). Zero-retention
mode, the PII scrubber, and soft-steering guardrails landed under Phase 5
(archived) and are not duplicated here.

---

### Phase 9 — Cache backend portability (pgvector, dense + hybrid)

**Status: ✅ implemented (2026-12-24; Phase 1 dense backend + 9.3 hybrid FTS/RRF parity).** Optional
cache backend for self-hosters who do not want to run a separate vector database.
Qdrant remains the default and reference; pgvector is opt-in. See
`docs/adr/0004-pgvector-cache-backend.md`.

- [x] **1. Backend port + seam** _(2026-12-23)_ — define a narrow cache-backend interface
      (`search_exact`, `query_dense`, `upsert`, `record_hit`, `delete_point`,
      eviction/retention) and move Qdrant-specific `models.Filter`/`Prefetch`/`PointStruct`
      construction behind it; extend `StorageFactory` (`api/app/core/storage.py`) with
      `CACHE_BACKEND=qdrant|pgvector`. Acceptance: router and admin controller depend
      only on the port; Qdrant behavior unchanged (snapshot green).
- [x] **2. pgvector schema + dense path** _(2026-12-23)_ — 3 vector columns (prompt/system/user)
      with HNSW, exact-hash unique index, payload/scope indexes, upsert, dense fast
      path (`>= 0.98` cosine gate), dense semantic search feeding the reranker,
      record-hit, and value-aware eviction/retention. Acceptance: exact + dense cache
      hits work end-to-end; fail-open preserved; contract tests pass on both backends.
- [x] **3. Hybrid parity (optional for beta)** — sparse retrieval via Postgres FTS or
      ParadeDB, with a versioned sparse tokenizer contract and per-backend calibrated
      thresholds. **Implemented 2026-12-24:** Postgres FTS (`simple` config,
      `sparse_document tsvector`, GIN index, migration `b1c2d3e4f5a6`) with
      versioned contract `pg-fts-simple-v1`; `query_points_rrf` fuses dense and
      `ts_rank_cd` lexical branches via RRF (`PGVECTOR_RRF_K`, default `60`) and
      uses calibrated `PGVECTOR_HYBRID_SEMANTIC_MIN_SCORE` (default `0.016`);
      `PGVECTOR_HYBRID_ENABLED=false` restores dense-only fallback. Qdrant
      remains the default/reference for exact BM25+RRF.
- [x] **4. Docs & support** _(2026-12-23)_ — `docs/limitations.md`, architecture map,
      `docs/capability-evidence.json`, and `/deps`/health naming updated; admin
      endpoints either backend-neutral or backend-gated.

**Explicitly not in scope:** replacing Qdrant as default, claiming behavioral
equivalence, or pgvector multi-region federation.

---

### Phase 4 remainder — cloud-tier follow-ups (outside the OSS repo)

Phase 4 itself is complete and archived; its OSS seams are recorded in
[`EXTENSION_SEAMS.md`](EXTENSION_SEAMS.md) and
[`archive/ROADMAP_HISTORY.md` §Phase 4](archive/ROADMAP_HISTORY.md#phase-4--open-core-structure-and-commercialization).
What remains is private-repo/cloud-tier work, tracked here so this file stays
the only open-work queue:

- [ ] **Portal** (Next.js, or `web/` behind auth): signup, org creation →
      provisions tenant (an `api_keys` row + RLS tenant id), key reveal, plan
      selection.
- [ ] **Metering worker**: reads `llm_usage` rows (cost fields already exist) →
      aggregates → Stripe usage records / internal balance decrement against
      the Redis `budget:` counter. Registers behind the `MeteringSink` seam.
- [ ] **Billing webhooks**: `trial → active → past_due → deprovisioned` toggles the
      tenant's key status (the existing 402 "budget exhausted" path is the
      enforcement hook), behind the `billing:*` feature gate.
- [ ] **Provisioning**: shared cluster — tenant = RLS tenant on a shared DB;
      dedicated tier = own Postgres schema / Qdrant collection / Redis
      namespace. Isolation is config, not code.

Sequencing within the remainder: metering first, then portal, then SSO
(SSO/SCIM stays cloud+enterprise tier; see the tier table in the archive).

### Cross-cutting (independent of phase)

Work that benefits every phase and can be tackled alongside any milestone.

- [x] **Cross-repo CI parity hardening** _(2026-12-29)_: Added
      `.github/workflows/sync-labels.yml` (from `nexestate`) to keep Dependabot
      labels (`dependencies`, `security`, `python`, `npm`, `github-actions`,
      `docker`) present; expanded `.github/dependabot.yml` with `npm` (`/web`)
      and `docker` (`/`); added `npx tsc --noEmit` typecheck to the `web` CI job;
      added sticky PR coverage summary comment generation (from `coverage.xml`) to
      the `backend` CI job; tightened `.github/workflows/dependabot-automation.yml`
      permissions to `contents: read`, `pull-requests: write`, `issues: write`.
      Per cross-repo policy, **Dependabot auto-merge remains commented out /
      disabled** pending manual review.
- [ ] **Multi-region cache federation (implementation)** — design only today:
      [`MULTI_REGION_CACHE_FEDERATION.md`](MULTI_REGION_CACHE_FEDERATION.md)
      records local-first reads + async replication of high-value entries off
      the Qdrant schema seams; replication ships disabled and no `replicate_*`
      task exists yet. Tracked, not scheduled; the pgvector variant is a
      separate, later decision (ADR 0004 non-goals).
- [x] **Prompt-level cost attribution** _(2026-11-04)_: `llm_usage_logs.prompt_hash`
      (SHA-256 of the _system_ prompt only, whitespace-normalized) is written by
      `LlmRouterService._log_usage` via `app.core.prompt_identity`. That module owns
      both directions of the prompt encoding, so write-time hashing and the backfill
      cannot drift. History is filled by
      `python -m app.scripts.backfill_prompt_hashes [--batch-size N] [--dry-run]`,
      which recovers the system prompt from stored `input_text` and **skips**
      unrecoverable rows (no system message, or content containing the segment
      separator) rather than guessing. The dashboard exposes
      `GET /api/v1/analytics/dashboard` → `prompt_breakdown` (requests, cost, tokens
      per hash, most expensive first); NULL hashes form an unattributed bucket.
      Migration `f6a7b8c9d0e1`. Tests: `analytics/tests/test_prompt_attribution.py`.
- [x] **OpenTelemetry (OTel) trace export** _(2026-11-04)_: optional OTel
      instrumentation emitting spans for each request lifecycle stage (cache lookup,
      embedding generation, provider call, cache write). `X-Correlation-ID` is the
      trace id. Export is opt-in: `OTEL_ENABLED` default `true`, but with
      `OTEL_EXPORTER_OTLP_ENDPOINT` unset traces stay in-process as a zero-overhead
      NoOp. `init_telemetry()` runs in the app lifespan and is fail-open — a bad
      endpoint logs a warning and leaves tracing NoOp, never blocking startup.
      Dependencies: `opentelemetry-api`, `opentelemetry-sdk`,
      `opentelemetry-exporter-otlp`.
- [x] **Test coverage expansion** _(2026-11-04)_: every listed path now has a
      dedicated file. Cache write failure isolation:
      `llm/tests/test_cache_write_failure_isolation.py`; fallback provider
      switchover: `llm/tests/test_router_resilience.py` (blocking and streaming);
      intent classifier timeout/degradation:
      `intent_classifier/tests/test_intent_classifier_degradation.py`; conversation
      chat with a cache hit:
      `conversation/tests/test_conversation_cache_hit.py`; concurrent quota
      enforcement: `llm_quota/tests/test_llm_quota_concurrency.py`; analytics
      aggregation: `analytics/tests/test_analytics_aggregation.py`.

### OSS free-tier / single-instance hardening

Open **OSS** work that makes the existing free/single-instance profile
(Render/Railway web service with no Redis, Qdrant, inference platform, or Celery
worker; Supabase Postgres; `web/` on Vercel) behave like a full gateway. This is
not cloud-tier work (no billing, portal, or Stripe) and needs no new infrastructure.
Pick the items in order; later items assume earlier ones. Each lands as a changeset
and passes the baseline quality gate
(`poetry run python -m compileall api/app && poetry run pytest tests/contract/test_openapi_snapshot.py && poetry run pytest tests/`).
The no-Redis / no-worker paths need their own tests, because they differ from the
full-stack default. This complements — and does not replace — the cloud-tier
[Phase 4 remainder](#phase-4-remainder--cloud-tier-follow-ups-outside-the-oss-repo).

| # | Item | Priority | Depends on | Why it matters on the free tier |
| - | ---- | -------- | ---------- | ------------------------------- |
| 1 | Cost on write (not in worker) | P0 | — | Spend/analytics read $0 without a worker |
| 2 | Postgres quota counters (no-Redis path) | P0 | — | No rate limits, budgets, or 402 without Redis |
| 3 | Postgres idempotency | P0 | — | Retries can double-bill without Redis |
| 4 | "SaaS free" surface profile + verification | P0 | — | Web pages 404 on the free profile |
| 5 | Usage/spend export (CSV/JSON) | P1 | 1 | Billing reconciliation without a worker |
| 6 | Cost in the response (metadata + header) | P1 | 1 | Clients see spend, not just tokens |
| 7 | Per-key fallback model chains | P1 | — | Reliability beyond global alias routing |
| 8 | Customer-facing usage summary | P1 | 1 | Fold into pending changeset #5; don't duplicate |
| 9 | Tenant-visible request log (scoped) | P1 | — | Debuggability without prompt bodies by default |
| 10 | Scheduled jobs via external cron | P2 | 2, 4 | Retention/backfill/cleanup need a runner |
| 11 | Free-tier keepalive + cold-start notes | P2 | — | Supabase pause / Render spin-down (mostly docs) |

#### P0 — make the free tier behave like a real gateway

- [x] **1. Cost on write, not in a worker** — compute cost inline in
      `LlmRouterService._log_usage` from the pricing catalog when the usage row is
      written; keep `process_uncalculated_costs` as backfill/recalc for price
      changes. Today the write path stores `cost=0.0,
      cost_calculated=not is_success` (`llm_router_service.py:3223`) and only the
      Celery beat job or the manual `POST /api/v1/llm-usage/calculate-costs`
      (`llm_usage_controller.py:174`) fills it in, so with no worker spend stays
      `$0`. Acceptance: with no worker, `cost`/`cost_calculated` are correct on the
      write path and analytics spend is non-zero; the job still backfills.
      **Implemented 2027-01-01:** `_log_usage` prices every row inline with
      `calculate_cost` (including provider-native prompt-cache reads/writes and
      `max(upstream_cached_tokens, upstream_cache_read_input_tokens)`) and persists
      `cost_calculated=True` plus `extra_metadata.cost_known` for all rows
      (priced, unpriced, BYOK, and failed calls, which store `cost=0.0`).
      `process_uncalculated_costs` remains an idempotent backfill/recalc job;
      covered by `api/app/modules/llm/tests/test_cost_on_write.py`.

- [ ] **2. Postgres-backed quota counters (no-Redis path)** — atomic upsert into a
      quota-usage table so RPM/TPM/budget still enforce (and `402` works) when
      Redis is absent; keep Redis as the fast path when present. Today
      `check_quota` reads/increments Redis and degrades to "infinite budget, RPM
      and TPM" when it is down (`llm_quota_service.py:228-239`). This is the main
      design decision: use a single atomic statement and verify concurrency/perf.
      Acceptance: with Redis disabled, limits still return `429`/`402` at the
      configured windows and multi-process counters do not lose increments.

- [x] **3. Postgres-backed idempotency** — unique key on
      (tenant, key, request hash) so retries dedupe and return the stored response
      without Redis; keep Redis as the fast path. Today the store is Redis-only
      and fail-open (`idempotency.py:8`). Acceptance: same key + different body
      returns `409`; in-progress duplicate returns `409`; expired keys fall
      through; all of the above works with Redis disabled.
      **Implemented 2027-01-02:** `idempotency_keys` table (unique
      `owner_hash`+`key_hash`, migration `e9f0a1b2c3d4`) backs the same
      `api/app/core/idempotency.py` API when Redis is absent; Redis stays the fast
      path, expired rows are ignored on lookup and re-claimed atomically, and any
      SQL error logs a warning and fails open. Covered by
      `api/app/modules/idempotency/tests/`.

- [ ] **4. "SaaS free" surface profile + verification** — enable
      `conversations,analytics,usage,quota,gateway,provider_credentials,
      tenant_policies` (and decide on `admin`) for the free profile, then verify
      each mounts and works without Redis/Qdrant/Celery at import and startup;
      make optional calls (e.g. `GET /api/v1/shadow-cache/summary`, which the
      analytics page calls at `web/src/app/analytics/page.tsx:352`) degrade instead
      of 404/500; add a startup check that warns when a mounted surface lacks its
      dependency. The free profile currently mounts only
      `health,models,chat,anthropic,api_keys` (`render.yaml:29`), so pages like
      `/conversations`, `/analytics`, `/traces`, `/quota`, and provider-credentials
      settings 404. Acceptance: those web pages load against the free profile, and
      a documented env/profile matrix shows what is on vs off.

#### P1 — high-value OSS features that fit the free tier

- [ ] **5. Usage/spend export (CSV/JSON)** per key/org/time range for billing
      reconciliation. DB-only, no new infra. Acceptance: filtered export matches
      the analytics totals for the same range.

- [ ] **6. Cost in the response** — include per-request `cost` / `cost_known` in
      the usage object and a response header. Depends on #1. Acceptance: cost
      matches the pricing catalog and the stored usage row.

- [ ] **7. Per-key fallback model chains** — try model A, on failure/429 fall
      through to B, beyond global alias routing. Acceptance: fallback triggers on
      the documented failure set and does not bypass quota or audit.

- [ ] **8. Customer-facing usage summary** — this overlaps the existing pending
      changeset `20261224-135750-add-per-tenant-usage-summary-api-an.md`
      (per-tenant usage summary API + admin key console view). Fold this item
      into that changeset rather than opening a duplicate; extend it with the
      export from #5 if desired.

- [ ] **9. Tenant-visible request log** — filtered list, no prompt bodies by
      default, honoring zero-retention; scope tightly because it is
      privacy-sensitive. Note `gateway_requests` stores `query_text`/`response_text`
      (`gateway_requests_model.py:21-22`), so decide the default redaction
      explicitly. Acceptance: RLS-scoped to the caller's tenant, and bodies
      excluded unless explicitly permitted.

#### P2 — operational (mostly deployment/docs)

- [ ] **10. Scheduled jobs via external cron** — no worker/cron on Render free, so
      run the retention sweep, cost backfill, and orphan cleanup via an external
      scheduler (Vercel Cron / GitHub Actions) hitting the existing admin endpoints
      (`POST /api/v1/admin/retention/sweep`,
      `POST /api/v1/llm-usage/calculate-costs`, the orphaned-org-cache cleanup
      task); make them idempotent and single-runner (advisory lock) so overlap is
      safe; document the cron. Depends on #2/#4 for the surfaces/endpoints
      involved.

- [ ] **11. Free-tier keepalive + cold-start notes** — a daily `/ready` ping
      prevents Supabase pausing (already documented in
      `docs/deployment/render-railway.md`) and expect 30–60 s Render free cold
      starts; add a static/edge ping or page if latency matters. Mostly
      docs/deployment, no gateway code.

## Model selection: laptop defaults vs cloud release

The defaults in `inference-platform/models.lock.yaml` are chosen for a 16 GB
laptop: each is the smallest checkpoint that is genuinely good at its job. The
measured cost of the five dense/cross-encoder roles is **1419 MB (was 1809 MB)**,
plus ~5 MB for BM25, with better quality in every role, and latency on an
M4/MPS stays at 10-30 ms per request.

| role        | local default (dim/disk)                              | why it stays                                                                                                                                                                                                     | production option                                                                                                                                                     |
| :---------- | :---------------------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `embed`     | `BAAI/bge-small-en-v1.5` (384, 128 MB)                | biggest quality step that keeps `dim=384`, so the Qdrant schema does not change: paraphrase 0.85 vs 0.62 for MiniLM                                                                                              | `Alibaba-NLP/gte-modernbert-base` (768) for long context, `Qwen/Qwen3-Embedding-0.6B` (1024) for multilingual / best quality                                          |
| `rerank`    | `Alibaba-NLP/gte-reranker-modernbert-base` (598 MB)   | half the size of `bge-reranker-base` (1.08 GB) and the only candidate that separates short query↔prompt pairs on the _raw-logit_ scale the confidence gate uses (0.80 relevant / 0.17 unrelated, vs 0.24 / 0.00) | `Qwen/Qwen3-Reranker-0.6B` (best multilingual, causal-LM head) or drop-in `jinaai/jina-reranker-v2-base-multilingual`, `BAAI/bge-reranker-v2-m3`                      |
| `relevance` | `cross-encoder/ms-marco-MiniLM-L-6-v2` (91 MB)        | already at the small-but-capable point for the 1..5 relevance scale                                                                                                                                              | `gte-reranker-modernbert-base`, or `ms-marco-MiniLM-L12-v2` for a cheap step up                                                                                       |
| `nli`       | `cross-encoder/nli-MiniLM2-L6-H768` (316 MB)          | same verdicts as `nli-deberta-v3-small` at 552 MB, 2x faster                                                                                                                                                     | `tasksource/ModernBERT-base-nli` — its label order differs, so the gateway's positional `[contradiction, entailment, neutral]` indexing must become label-keyed first |
| `zero-shot` | `MoritzLaurer/ModernBERT-base-zeroshot-v2.0` (289 MB) | binary entailment: 0.974 invoice→billing, 0.998 password reset (the 3-way `nli` model scored 0.956 / 0.079); intent labels need claim-shaped `hypotheses`, not noun labels (6/6 vs 5/6, measured)                | `MoritzLaurer/ModernBERT-large-zeroshot-v2.0` (792 MB)                                                                                                                |
| `sparse`    | `Qdrant/bm25` (~5 MB)                                 | tokenizer identity is the contract; no reason to move                                                                                                                                                            | same                                                                                                                                                                  |

### Before a cloud release

1. **Pick the upgrades you actually need.** Dense and rerank are the two that buy
   measurable quality; a single English deployment rarely needs the multilingual
   variants.
2. **`embed` first, because it changes storage.** A `dim` change needs a new Qdrant
   collection (`dim` is fixed at creation), then re-embed:
   `QDRANT_COLLECTION... : poetry run python -m app.scripts.migrate_embeddings --target embeddings_multivector_v2 --write`.
   Without the re-embed, old points are not _corrupted_, they are quarantined: the
   semantic search filters on `payload.embedding_model`, so a warm cache simply
   goes cold.
3. **Bump the version tags that make a swap visible**: `EMBEDDING_VERSION`,
   `RERANKER_VERSION`, and `PROMPT_VERSION` if prompts changed. Cached points are
   filtered on all of them.
4. **Recalibrate the scores the swap moves — this is not optional for `rerank`.**
   `InferenceClient.rerank` returns `score_raw`, and `CACHE_CONFIDENCE_THRESHOLDS`
   (0.85–0.98) are compared against that raw logit scale. A model with the same
   ranking but a different scale silently turns the semantic cache off: the
   146 MB mxbai reranker scored 0.06 raw for a paraphrase where this one scores
   0.80, so nothing ever cleared the gate. Run
   `python -m app.scripts.calibrate_reranker --source audit` once shadow audits
   have accumulated (or `--source static` for an offline replay), then check the
   eval goldens (`inference-platform/evals/check.py`) — several of them pin a
   specific model's spread on purpose. Verify with a live shadow request that a
   known paraphrase lands in the band you expect, not merely that the ranking is
   right.
5. **Pin revisions.** `uv run python tools/pin_models.py --write` in
   `inference-platform/` records the Hugging Face SHAs so a cloud rollout cannot
   silently pull a different checkpoint than staging.
6. **Warm the weights.** Bake them into the image (`--build-arg PREFETCH=1`) or
   give the chart a model PVC with `modelCache.prefetch.enabled=true`; a cold
   engine pays a 2.5 GB download before it can serve.

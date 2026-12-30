# API Reference

Base URL for local development: `http://localhost:8000`. All JSON endpoints live
under `/api/v1`. Interactive docs are served at `/docs` (Swagger) and `/redoc`.

**The authoritative contract is the generated OpenAPI document**, snapshotted in
`tests/contract/snapshots/openapi.json` and enforced by
`tests/contract/test_openapi_snapshot.py`. This page documents the cross-cutting
conventions (auth, headers, errors) and indexes every operation; for exact request
and response schemas, use `/docs` or `GET /openapi.json`, or read the snapshot. If
this page and the snapshot ever disagree, the snapshot wins.

## Conventions

### Response envelope

Most non-chat endpoints wrap their payload in `BaseAPIResponse`:

```json
{
  "success": true,
  "response": {},
  "status_code": 200,
  "error_message": null,
  "error_code": null
}
```

The completion endpoints are the exception: they return a bare
`ChatCompletionResponse` (OpenAI shape) or Anthropic `message` object for SDK
compatibility.

### Identity headers

| Header                                             | Used by                                                                      | Effect                                                                                                                                                                                                         |
| -------------------------------------------------- | ---------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `X-API-Key`                                        | analytics, gateway-requests, llm-usage reads, chat, conversations, user keys | Resolved server-side to a `tenant_id`/`user_id`; establishes the Postgres RLS context. **Required** by analytics, gateway-requests, and llm-usage reads; **optional but validated** on chat and conversations. |
| `Authorization: Bearer <key>`                      | same                                                                         | Alias for `X-API-Key` so OpenAI SDK clients work unchanged. `X-API-Key` takes precedence when both are sent.                                                                                                   |
| `Authorization: Bearer <supabase-jwt>` (+ optional `X-Organization-ID`) | `/api/v1/user/*`, `/api/v1/orgs/*`, and org-scoped data-plane routes | Human user session. `X-Organization-ID` verifies active organisation membership (numeric org id, slug, or `org_...` tenant id), rebinds tenant/RLS to the organisation tenant, and enforces the member's org scopes (`org:*`, `<resource>:read|write`). |
| `X-Admin-Key`                                      | `/api/v1/admin/*`, trace/usage writes, verifier                              | Scoped operator credential. Required by every admin route; see [Admin authentication](#admin-authentication).                                                                                                  |
| `X-Session-ID` / `X-EchoGate-Session-ID`           | chat                                                                         | Binds the request to a session cache scope.                                                                                                                                                                    |
| `X-Conversation-ID` / `X-EchoGate-Conversation-ID` | chat                                                                         | Binds the request to a conversation cache scope.                                                                                                                                                               |
| `Idempotency-Key`                                  | chat, messages                                                               | Optional. Replays the stored non-streaming response for the same tenant + key + request hash; same key with a different body returns `409`. Streaming requests with an idempotency key are rejected (`400`).   |
| `X-Request-ID` / `X-Correlation-ID`                | all                                                                          | Accepted and echoed back for tracing.                                                                                                                                                                          |

`X-API-Key` (or its Bearer alias) or a verified Supabase user JWT are the **only**
sources of tenant and user identity. `tenant_id` and `user_id` are not request
fields: a body carrying them is parsed and the values discarded. The former
caller-supplied `X-Tenant-ID` / `X-User-ID` headers are ignored — honouring them
let anyone who could reach the gateway choose the tenant its request ran as.
An org context is never caller-selected without membership verification; an
unknown/inactive membership is rejected with `403` (and the endpoint-specific
scope may then return `403` as well).

The chat controller also accepts `session_id` and `conversation_id` in the JSON
body; body values win over headers.

### Control and optimization headers

| Header                                                     | Direction | Used by                       | Effect                                                                                                                           |
| ---------------------------------------------------------- | --------- | ----------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `X-EchoGate-Prompt-Optimization` / `X-Prompt-Optimization` | Request   | chat, messages, conversations | `true`, `false`, or comma-separated strategies: `whitespace`, `session-dedup`, `json-table`, `ccr`, `headroom-trim`, `compress`. |
| `X-EchoGate-Prompt-Optimization-CCR-Turns`                 | Request   | same                          | Integer (default `5`): recent turns kept in full fidelity when CCR is active.                                                    |
| `X-EchoGate-Cache` / `X-Cache-Control`                     | Request   | same                          | `true` to enforce, `false` / `bypass` / `off` / `no-cache` to bypass and force a fresh provider call (`X-Cache: BYPASS`).        |
| `X-EchoGate-Cache-TTL` / `X-Cache-TTL`                     | Request   | same                          | Integer seconds override for cache retention across Redis and Qdrant.                                                            |
| `X-EchoGate-Retries` / `X-Retries`                         | Request   | same                          | Integer 0–10: maximum retry attempts against the upstream provider.                                                              |
| `X-EchoGate-Stream-Pacing` / `X-Stream-Pacing`             | Request   | same                          | `natural` / `true`, `off` / `false` / `instant`, or a float millisecond delay.                                                   |
| `X-Timeout-Budget-Ms` / `X-EchoGate-Timeout-Budget-Ms`     | Request   | same                          | Millisecond timeout budget for upstream generation.                                                                              |
| `X-Cache-Prefer: instant`                                  | Request   | chat (`stream: true`)         | Serve a hit as one JSON body instead of replaying SSE chunks.                                                                    |
| `X-EchoGate-Prompt-Optimization`                           | Response  | same                          | `applied` when optimization changed the prompt and saved tokens.                                                                 |
| `X-EchoGate-Prompt-Savings`                                | Response  | same                          | `tokens=<n>,chars=<n>`.                                                                                                          |
| `X-Gateway-Degradation`                                    | Response  | same                          | `none`, `fallback`, `cache_degraded`, … Error responses use `none` for `4xx` and `hard_down` for terminal `5xx`.                 |
| `X-EchoGate-Error-Code`                                    | Response  | chat, messages                | Stable classification (`provider_rate_limit`, `provider_unavailable`, …).                                                        |
| `X-Cache`                                                  | Response  | chat, messages                | `HIT`, `MISS`, or `BYPASS`.                                                                                                      |
| `X-EchoGate-Provider-Resolved` / `X-EchoGate-Model-Resolved` | Response | chat, messages, conversations | Concrete provider/model that served an `auto` or alias request across buffered and streaming paths.                             |
| `X-EchoGate-Route-Attempts`                                | Response  | chat, messages, conversations | Bounded ASCII JSON (max 8 attempts) of candidates tried, skipped reasons, upstream status, and transient signals; SSE error payloads include the same attempts. |
| `X-EchoGate-Quota-Reason`                                  | Response  | chat, messages                | Caller-safe explanation when quota or bulkhead shedding refuses a request (e.g. RPM/TPM/concurrency).                            |
| `X-EchoGate-Idempotency-Replay`                            | Response  | chat, messages                | `true` when the response was replayed from a stored idempotency record.                                                          |
| `anthropic-version`                                        | Response  | messages                      | Always `2023-06-01` for Anthropic client compatibility.                                                                          |

### Chat authentication

`POST /api/v1/chat/completions` runs two guards, in order:

1. **Optional API key auth.** A supplied key must resolve to an active tenant key,
   otherwise `401`. With no key the request proceeds as the `anonymous` tenant
   under the default quota limits.
2. **Quota guard** — RPM/TPM/budget enforcement.

Auth runs first so an invalid key is rejected without consuming rate-limit budget.
Supplying an unusable key is always an error; only _omitting_ one is anonymous.

### Rate-limit headers

Every guarded route advertises the caller's remaining budget so clients can
self-throttle: `X-RateLimit-Limit-Requests`, `X-RateLimit-Remaining-Requests`,
`X-RateLimit-Reset-Requests`, `X-RateLimit-Limit-Tokens`,
`X-RateLimit-Remaining-Tokens`, `X-RateLimit-Reset-Tokens`, and `Retry-After`
(`429`/`503` only).

Counters are per bucket: the resolved API key for keyed callers, or
`anon:<sha256-prefix>` for anonymous ones. Reset values come from live Redis key
TTLs, clamped to the 60s window; if Redis is unreachable the gateway degrades to
"unlimited" and still emits the headers. Streamed responses carry the same
headers, set before the first chunk.

### Error behavior

The two SDK completion surfaces answer with the provider-native envelope so the
official SDKs raise typed errors; gateway-native routes keep FastAPI's
`{"detail": ...}`.

| Surface                                      | Error body                                                    |
| -------------------------------------------- | ------------------------------------------------------------- |
| `POST /api/v1/chat/completions`              | `{"error": {"message", "type", "param"?, "code"?}}` (OpenAI)  |
| `POST /v1/embeddings`, `POST /v1/rerank` (and `/api/v1` aliases) | Same OpenAI-shaped error envelope (including structured `503 inference_unavailable`) |
| `POST /api/v1/messages`, `POST /v1/messages` | `{"type": "error", "error": {"type", "message"}}` (Anthropic) |
| Everything else                              | `{"detail": ...}`                                             |

On the OpenAI surface `code` is the gateway/provider `error_code` when one
exists, never a numeric status. Validation failures keep status `422` and name the
first failing field in `param` (OpenAI) or prefix it to the message. Any
`error_code` is also echoed in `X-EchoGate-Error-Code`.

- `400` — validation error, unsupported service, or a model outside the provider's allowlist.
- `401` — key supplied but missing, unknown, revoked, or expired.
- `402` — prepaid budget exhausted (`budget:<api_key>` ≤ 0 in Redis).
- `403` — a valid admin key lacks the scope the route requires.
- `404` — resource not found on CRUD endpoints.
- `409` — idempotency conflict: same key reused with a different request body, or same key already in progress.
- `429` — RPM/TPM quota exceeded, generic per-IP request rate limit reached, or global/per-provider bulkhead shedding load.
- `500` — unexpected controller error.
- `503` — no candidate provider could answer (all targets failed, breaker open, or
  a stream broke after starting). Retryable `503`s carry `Retry-After`: the longest
  remaining breaker recovery window among candidates, else
  `RETRY_AFTER_DEFAULT_SECONDS` (5).

`Retry-After` is deliberately absent from `400`, `401`, `402`, and `403`: the same
request would fail again, so a wait only wastes the caller's budget.

## Endpoint index

Every operation in the snapshot, grouped by surface. Descriptions here are short;
schemas and full parameter lists live in `/docs`.

### Completion surfaces

| Method | Path                       | Notes                                                                                        |
| ------ | -------------------------- | -------------------------------------------------------------------------------------------- |
| `POST` | `/api/v1/chat/completions` | OpenAI-compatible chat, streaming and non-streaming.                                         |
| `POST` | `/api/v1/messages`         | Native Anthropic Messages, streaming and non-streaming.                                      |
| `POST` | `/v1/messages`             | `api/v1` alias used by Anthropic SDKs.                                                       |
| `POST` | `/api/v1/chat/estimate`    | Prompt tokens + cheapest-first cost matrix across enabled models, no provider call.          |
| `GET`  | `/v1/models`               | Model list in the envelope selected by `anthropic-version`.                                  |
| `GET`  | `/api/v1/models`           | Same list. `?include_unavailable=true` with an admin key shows disabled/unconfigured models. |

### Data plane (embeddings and rerank)

Both surfaces use the same optional-key auth, RPM/TPM quota buckets (provider
`inference`), usage log, and gateway trace as chat. They call
`inference-platform/` over HTTP; because they are primary capabilities, an
inference outage returns a structured OpenAI-shaped `503` with
`error_code: "inference_unavailable"` and `Retry-After` instead of failing open.

| Method | Path                    | Notes                                                                                      |
| ------ | ----------------------- | ------------------------------------------------------------------------------------------ |
| `POST` | `/v1/embeddings`        | OpenAI-compatible embeddings (`model`, `input`, `dimensions`, `encoding_format`, `user`).  |
| `POST` | `/api/v1/embeddings`    | Same, under the gateway's documented API prefix.                                           |
| `POST` | `/v1/rerank`            | Cohere/Jina-compatible rerank (`query`, `documents` or `texts`, `top_n`, `return_documents`). |
| `POST` | `/api/v1/rerank`        | Same, under the gateway's documented API prefix.                                           |

OpenAI SDK example: `OpenAI(base_url="http://localhost:8000/v1", api_key="<key>")`
then `client.embeddings.create(model="text-embedding-3-small", input=[...])`.
Known OpenAI/Cohere/Jina model aliases route to the configured embed/rerank role;
a custom model id is forwarded to the engine. Responses include the served
`model` and usage; rerank results expose `relevance_score`, `score`, and
`score_raw`, with optional `document.text` when `return_documents=true`.

### Stateful conversations

| Method   | Path                                           | Notes                                                     |
| -------- | ---------------------------------------------- | --------------------------------------------------------- |
| `GET`    | `/api/v1/conversations`                        | List (RLS-scoped).                                        |
| `POST`   | `/api/v1/conversations`                        | Create a thread.                                          |
| `GET`    | `/api/v1/conversations/{conversation_id}`      | Thread with messages.                                     |
| `PATCH`  | `/api/v1/conversations/{conversation_id}`      | Rename.                                                   |
| `DELETE` | `/api/v1/conversations/{conversation_id}`      | Cascade delete.                                           |
| `POST`   | `/api/v1/conversations/{conversation_id}/chat` | History-aware completion; persists both turns atomically. Optional `replace_from_message_id` replays from a user turn and replaces it and all later turns. |
| `PATCH`  | `/api/v1/conversations/{conversation_id}/messages/{message_id}` | Edit an assistant message in place without changing message order. |

### Health and root

| Method | Path                                      | Notes                                                                                         |
| ------ | ----------------------------------------- | --------------------------------------------------------------------------------------------- |
| `GET`  | `/`                                       | App metadata.                                                                                 |
| `GET`  | `/api/v1/health`                          | Basic health.                                                                                 |
| `GET`  | `/live`, `/api/v1/health/live`            | Process liveness only.                                                                        |
| `GET`  | `/ready`, `/api/v1/health/ready`          | Readiness; gates on Postgres only (1s timeout).                                               |
| `GET`  | `/health/deps`, `/api/v1/health/deps`     | Non-gating dependency roll-up (Postgres, Redis, Qdrant, Celery). Always `200`; read `status`. |
| `GET`  | `/health/worker`, `/api/v1/health/worker` | Celery worker readiness.                                                                      |
| `GET`  | `/health/celery`, `/api/v1/health/celery` | Celery worker and broker readiness alias.                                                     |
| `GET`  | `/metrics`                                 | Prometheus text exposition (request/error/latency, cache by layer, time/cost saved, quota rejections, provider errors, breaker state, queue depth). Not in OpenAPI. Disabled with `METRICS_ENABLED=false` (404); metric failures are fail-open. |

Redis and Qdrant are degradable, so a cache blip must not evict every replica
from the load balancer: they are reported on `/health/deps`, never on `/ready`.
Every `GET` route (including `/`, health probes, and `/metrics`) also answers
`HEAD` with the same status and headers (including `Content-Length`) and an
empty body, so uptime monitors do not receive `405`.

### Traces, analytics, shadow cache

An optional `?tenant_id=` filter on these tenant-key reads must name the tenant
resolved from the API key; a different value is rejected with `403` and
`error_code: tenant_scope_violation`. Admin cache diagnostics are the exception:
they take an explicit `?tenant_id=` with an admin key.

| Method | Path                                                                 | Notes                                                                  |
| ------ | -------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| `GET`  | `/api/v1/gateway-requests/`                                          | List traces (`skip`, `limit`). Tenant key required.                    |
| `GET`  | `/api/v1/gateway-requests/{log_id}`                                  | Trace with latency breakdown and judge scores. Tenant key required.    |
| `GET`  | `/api/v1/gateway-requests/by-hash/{exact_hash}`                      | Lookup by exact cache hash. Tenant key required.                       |
| `POST` | `/api/v1/gateway-requests/`, `PUT` `/{log_id}`, `DELETE` `/{log_id}` | Operator-only: admin key with `gateway:write`.                         |
| `GET`  | `/api/v1/gateway-requests/pending-evaluations`                       | Rows awaiting judge evaluation. Admin key with `gateway:read`.         |
| `POST` | `/api/v1/gateway-requests/evaluate`                                  | Queue evaluation for pending rows. Admin key with `gateway:write`.     |
| `GET`  | `/api/v1/analytics/dashboard`                                        | KPIs, cache performance, model breakdown (with `cost_known`), latency, prompt attribution, metadata spend/latency split (`?group_by=...`), and an explicit `unpriced` bucket for `cost_known=false` usage. |
| `GET`  | `/api/v1/analytics/group-by`                                         | Standalone metadata group-by (`group_by`, `time_range`/`start_time`/`end_time`); returns requests, cost, tokens, avg latency, and cache-hit rate per tag value. |
| `GET`  | `/api/v1/analytics/latency`                                          | Latency percentiles.                                                   |
| `GET`  | `/api/v1/shadow-cache/summary`                                       | Would-be hit rate, equivalence, projected savings, readiness verdict.  |
| `GET`  | `/api/v1/shadow-cache/evaluations`                                   | Per-evaluation drill-down.                                             |

Metadata group-by accepts only the bounded attribution tags `app`, `agent`,
`workflow`, and `customer_id`. Spend comes from `llm_usage_logs.metadata` and
latency from `gateway_requests.metadata`; rows without the tag are reported in
an `Unattributed` bucket (`value: null`) so the split still sums to the window.
Requests whose provider/model has no catalog price (`cost_known=false`, including
rows whose persisted `extra_metadata.cost_known` is false) are surfaced in the
`unpriced` bucket (`requests`, `total_tokens`, and per-model rows) and in
`kpis.unpriced_requests` / `kpis.unpriced_tokens` instead of silently counting
as known $0 spend. Explicitly free models (e.g. `ollama` or `:free` OpenRouter
entries) are known-priced at $0 and are not unpriced.

### Usage and diagnostics

| Method | Path                                                              | Notes                                                                                   |
| ------ | ----------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| `GET`  | `/api/v1/llm-usage/`, `/api/v1/llm-usage/{log_id}`                | List / read usage logs. Tenant key required.                                            |
| `POST` | `/api/v1/llm-usage/`, `PUT`/`DELETE` `/api/v1/llm-usage/{log_id}` | Usage-log writes. Admin key with `usage:write`.                                         |
| `POST` | `/api/v1/llm-usage/calculate-costs`                               | Queue background cost calculation. Admin key with `usage:write`.                        |
| `POST` | `/api/v1/chat/completions/semantic-search`                        | Candidate retrieval only. Admin key with `cache:read`; `?tenant_id=` selects the scope. |
| `POST` | `/api/v1/chat/completions/exact-search`                           | Exact lookup only. Admin key with `cache:read`.                                         |
| `POST` | `/api/v1/chat/completions/cache-save`                             | Write a `{request, response}` pair directly. Admin key with `cache:write`.              |
| `POST` | `/api/v1/qdrant/search`                                           | Dense search across tenants. Admin key with `cache:read`.                               |
| `POST` | `/api/v1/qdrant/search/rrf`                                       | Hybrid dense + sparse RRF search. Admin key with `cache:read`.                          |
| `POST` | `/api/v1/verifier/predict/rerank`                                 | Cross-encoder rerank of candidate strings. Admin key with `gateway:read`.               |
| `GET`  | `/api/v1/chat/quota`                                              | Caller-scoped RPM/TPM window snapshot for the current key or anonymous bucket without incrementing counters; optional `provider`/`model` scope. |

### Admin operations

| Method                 | Path                                       | Notes                                                                                                                                                                                                         |
| ---------------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET`/`POST`           | `/api/v1/admin/api-keys/`                  | List / create keys.                                                                                                                                                                                           |
| `DELETE`               | `/api/v1/admin/api-keys/{key_id}`          | Revoke.                                                                                                                                                                                                       |
| `POST`                 | `/api/v1/admin/api-keys/{key_id}/rotate`   | Replace with a grace-period expiry on the old key.                                                                                                                                                            |
| `GET`                  | `/api/v1/admin/tenants/usage`              | Per-tenant requests, spend, tokens, avg latency, cache-hit rate, and active/total key counts (`keys:read` scope); optional `time_range`/`start_time`/`end_time`/`tenant_id`. Never includes key material. |
| `GET`/`POST`           | `/api/v1/admin/llm-quota/`                 | List / create quota rules.                                                                                                                                                                                    |
| `GET`/`PATCH`/`DELETE` | `/api/v1/admin/llm-quota/{rule_id}`        | Read / update / delete a rule.                                                                                                                                                                                |
| `GET`                  | `/api/v1/admin/llm-quota/effective`        | Resolved limits for a caller.                                                                                                                                                                                 |
| `GET`                  | `/api/v1/admin/llm-quota/tenants`          | Tenants with rules.                                                                                                                                                                                           |
| `POST`                 | `/api/v1/admin/cache/warmup`               | Batch `(request, response)` seeding; per-item failures reported.                                                                                                                                              |
| `POST`                 | `/api/v1/admin/cache/search`               | Semantic or exact cache search (`mode: "exact"`).                                                                                                                                                             |
| `DELETE`               | `/api/v1/admin/cache/entry/{point_id}`     | Evict one entry across Qdrant + Redis.                                                                                                                                                                        |
| `POST`                 | `/api/v1/admin/cache/evict`                | Filtered bulk eviction, dry-run by default, capped at 1000 per call.                                                                                                                                          |
| `GET`                  | `/api/v1/admin/audit-log/`                 | Append-only audit trail of privileged actions (`audit:read` scope); filters by actor, action, target, request id, and time range. Every successful mutating admin request writes exactly one row (fail-open). |
| `GET`                  | `/api/v1/admin/webhook-dead-letters/`      | Inspect exhausted webhook deliveries newest-first (`webhooks:read` scope); filters by `event_type`, `delivery_id`, and time range. Rows store the sanitized event and last error, never prompt/key material. |
| `GET`                  | `/api/v1/admin/webhook-dead-letters/{dead_letter_id}` | Fetch one dead-lettered delivery by id (`webhooks:read`).                                                                                       |
| `POST`                 | `/api/v1/admin/retention/sweep`            | Run DB retention sweep now (also runs via Celery beat). Dry-run by default; `retention:write`.                                                                                                                |
| `POST`                 | `/api/v1/admin/tenants/{tenant_id}/export` | Export tenant-scoped DB rows (RLS-scoped). `retention:read`.                                                                                                                                                  |
| `POST`                 | `/api/v1/admin/tenants/{tenant_id}/erase`  | Erase tenant DB rows + Qdrant/Redis cache entries. Dry-run by default; real erase requires `confirm=true`; `retention:write`.                                                                                 |
| `GET`/`POST`           | `/api/v1/admin/tenant-models/`             | List / allow a model for a tenant (`keys:read` / `keys:write`).                                                                                                                                               |
| `GET`                  | `/api/v1/admin/tenant-models/effective`    | Resolve a tenant's effective `{provider: [models]}` set (`keys:read`).                                                                                                                                        |
| `PATCH`/`DELETE`       | `/api/v1/admin/tenant-models/{tenant_id}/{service}/{model}` | Activate/deactivate or delete an allowlist row (`keys:write`).                                                                                                                                |
| `POST`                 | `/api/v1/admin/provider-credentials/kek/rewrap` | Re-encrypt active BYOK credentials to a target KEK version (`byok:admin`); returns `rewrapped`/`skipped` counts.                                                                                         |

### Organizations and workspaces (Supabase auth)

Each organisation owns an isolated `org_<uuid>` tenant. Members carry org-scoped
permissions from the fixed org-safe set (`org:read`, `org:write`,
`members:read`, `members:write`, `keys:read`, `keys:write`, `byok:read`,
`byok:write`, `gateway:read`, `gateway:write`, `cache:read`, `usage:read`,
`quota:read`, `policy:read`, `policy:write`, or `org:*`). Organisation routes
authenticate with the user's Supabase JWT and must **not** send a stale
`X-Organization-ID` header.

| Method   | Path                                              | Notes |
| -------- | ------------------------------------------------- | ----- |
| `GET`    | `/api/v1/orgs/scopes`                             | List valid org member scopes. |
| `GET`/`POST` | `/api/v1/orgs`                                | List caller's organisations (`include_inactive`) / create an organisation (`org:*` for creator). |
| `GET`/`PATCH`/`DELETE` | `/api/v1/orgs/{org_id}`            | Read (`org:read`), update (`org:write`), or delete (`org:*`; purges tenant data + cache). |
| `GET`/`POST` | `/api/v1/orgs/{org_id}/members`               | List members (`members:read`) / add or invite a member (`members:write`; cannot grant scopes you lack). |
| `PATCH`/`DELETE` | `/api/v1/orgs/{org_id}/members/{member_id}` | Update status/scopes or remove a member (`members:write`; last active admin is protected). |
| `POST`   | `/api/v1/orgs/{org_id}/members/{member_id}/accept` | Accept the caller's own invited membership. |
| `POST`   | `/api/v1/orgs/{org_id}/accept`                    | Accept the caller's own pending invitation for the org (no member id required). |

### BYOK provider credentials (Supabase auth)

These routes act on the caller's own tenant (or the org selected through
`X-Organization-ID`), not through `X-Admin-Key`.

| Method   | Path                                     | Notes                                                      |
| -------- | ---------------------------------------- | ---------------------------------------------------------- |
| `GET`    | `/api/v1/user/provider-credentials`      | List credential metadata (never secrets).                  |
| `POST`   | `/api/v1/user/provider-credentials`      | Store an encrypted provider key; returns metadata only.    |
| `DELETE` | `/api/v1/user/provider-credentials/{credential_id}` | Revoke a tenant credential.                     |

### User keys and session (Supabase auth)

Present only when Supabase auth is configured; these act on the caller's own
tenant (or the org selected through `X-Organization-ID`), not through
`X-Admin-Key`.

| Method       | Path                                    | Notes                                      |
| ------------ | --------------------------------------- | ------------------------------------------ |
| `GET`        | `/api/v1/user/me`                       | Authenticated session profile.             |
| `GET`/`POST` | `/api/v1/user/api-keys`                 | List / create keys for the current tenant. |
| `DELETE`     | `/api/v1/user/api-keys/{key_id}`        | Revoke.                                    |
| `POST`       | `/api/v1/user/api-keys/{key_id}/rotate` | Rotate.                                    |

## Admin authentication

`X-Admin-Key` is a separate credential type from tenant API keys. Keys live in
`admin_api_keys` and are minted only by the CLI, never over HTTP:

```bash
poetry run python -m app.scripts.create_admin_key create \
  --name "ops" --scopes "admin:*,cache:read,cache:write" --expires-in-days 90
```

- The plaintext (`ega_...`) is shown once; only a hash is stored.
- Scopes are enforced per route (`cache:read`, `cache:write`, `gateway:read`,
  `gateway:write`, `usage:write`, `quota:*`, `keys:*`, `policy:*`, `audit:read`,
  `retention:read`, `retention:write`, `byok:admin`, `webhooks:read`,
  `webhooks:write`, `admin:*`).
- `admin:*` grants every scope; a narrower key must carry the route's scope.
- An expired or revoked key is a `401`; an unscoped key is a `403`.

## Allowed models

`ALLOWED_MODELS` in `api/app/modules/chat/chat_schema.py` is the static allowlist;
`ALLOWED_MODELS_JSON` extends it at runtime and `MODEL_ALIASES_JSON` maps aliases
(`fast`, `cheap`, `quality`) to ranked `(provider, model)` pairs. A request for a
model outside the resolved set is a `400`. Tenants with an entry in
`tenant_model_allowlist` are further restricted to their effective set: gated
models return `403` with `allowed_models` on chat and messages, and `/v1/models`
lists only reachable models. `/v1/models` reports what is actually reachable, so
prefer it over hardcoding.

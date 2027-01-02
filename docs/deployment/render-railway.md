# Deploying Echo Gate API on Render and Railway (free tiers)

> **Non-normative walkthrough.** This is an end-to-end example for two hosting
> profiles, not part of the architecture, API, or configuration contract. Those
> live in `docs/ARCHITECTURE.md`, `docs/API_REFERENCE.md`, and
> `docs/CONFIGURATION.md`; if this page disagrees with them, they win. The
> supported deployment paths are `deploy/compose/` and `deploy/helm/`.

This guide covers running the same LLM-only Echo Gate API image on either
**Render** or **Railway** free tiers, while keeping **Supabase Free Postgres**
and the **Vercel `web/` frontend** connected. Both hosts consume the same
repository artifacts:

- [`render.yaml`](../../render.yaml) — Render Blueprint (single free Docker web service)
- [`railway.json`](../../railway.json) — Railway build/deploy reference config
- [`Dockerfile`](../../Dockerfile) — binds `${PORT:-8000}`, which both platforms inject

Profile summary:

- API image: `CACHE_MODE=disabled`, no Redis, no Qdrant, no inference platform,
  no Celery workers.
- Database: Supabase Postgres via the **session pooler** (not transaction mode).
- Frontend: Vercel `web/` project pointed at the API via
  `NEXT_PUBLIC_API_BASE_URL`, with `CORS_ORIGINS` allowing the Vercel origin.
- Auth: `ALLOW_ANONYMOUS=false`; Supabase JWT verification enabled when the web
  UI is connected; keys stored as SHA-256 hashes in `api_keys`.

For the deeper rationale of the minimal profile (why no Redis/Qdrant/inference
is deployed, Supabase schema/migration steps, and key hashing), see
[`llm-only-free-tier.md`](./llm-only-free-tier.md). This page focuses on the
side-by-side host setup, the Vercel reconnection, and the free-tier limits.

---

## 1. Render vs. Railway at a glance

| Topic            | Render                                                         | Railway                                                                                  |
| ---------------- | -------------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| Repo config      | [`render.yaml`](../../render.yaml) Blueprint                   | [`railway.json`](../../railway.json) (compatibility/reference; mirror in dashboard/IaC)  |
| Builder          | Docker, `dockerfilePath: ./Dockerfile`, context `.`            | Dockerfile builder, `dockerfilePath: Dockerfile`                                         |
| Health check     | `/live` (does not touch Postgres)                              | `/live`, `healthcheckTimeout: 60`                                                        |
| Restart          | Render platform default                                        | `ON_FAILURE`, max 3 retries                                                              |
| Free compute     | 0.1 CPU, 512 MB RAM; 750 shared workspace instance-hours/month | 0.5 GB RAM; $1/month recurring credit after trial                                        |
| Idle behavior    | Spins down after 15 minutes idle; ~30–60 s cold start          | Services sleep; similar cold start                                                       |
| Config-as-Code   | Blueprint is the primary config                                | Config as Code (`railway.json`/`railway.toml`) deprecated — use dashboard or Railway IaC |
| Recommended role | Primary free-tier target                                       | Fallback / alternative (credit is easy to exhaust)                                       |

Both platforms inject `PORT`; the image already binds it. Neither should be
given a disk, cron job, worker, Redis, or Qdrant service for this profile.

---

## 2. Prerequisites (shared by both hosts)

1. **Supabase project** (free plan), with the baseline migration applied from
   your machine as the table owner and the `echo_gate_app` role created. Follow
   [`llm-only-free-tier.md` §3](./llm-only-free-tier.md#3-supabase-setup).
2. **Application API key** hashed into `api_keys` (same section). Keep the
   plaintext `eg_...` key for smoke tests and clients; it is only shown once.
3. **At least one provider credential** (`GROQ_API_KEY`, `OPENROUTER_API_KEY`,
   `GEMINI_API_KEY`, `OPENAI_API_KEY`, or `CLAUDE_API_KEY`).
4. **Vercel `web/` project** if you want the browser UI; see
   [`vercel.md`](./vercel.md).

Migrations are never run by the host: Render's free tier has no shell or
one-off jobs, and Railway free does not provision a migration workflow either.
Run `alembic upgrade head` locally with `MIGRATION_DATABASE_URL` before the
first keyed request. Do **not** set `MIGRATION_DATABASE_URL` on either host.

---

## 3. Render setup (`render.yaml` Blueprint)

### 3.1 Create the service

1. In Render, choose **New → Blueprint** and select the `echo-gate`
   repository, or create a **Web Service** manually with the same settings.
2. The root [`render.yaml`](../../render.yaml) declares one free Docker web
   service (`echo-gate-api`) on branch `staging` with `autoDeploy: false` and
   health check `/live`.
3. Confirm: runtime **Docker**, Dockerfile path `./Dockerfile`, context `.`,
   health check path `/live`, plan **Free**, manual promotion.
4. Do **not** add a disk, cron job, worker, Redis, Qdrant, or a Render Postgres.

Render injects `PORT`; no start command override is needed. The Blueprint sets
non-secret defaults and marks secrets with `sync: false`; set those in the
Render dashboard (or sync a `.env` file that is never committed).

### 3.2 Render environment variables

Set the `sync: false` values from [`render.yaml`](../../render.yaml):

- `DATABASE_URL`, `DATABASE_URL_READ` — Supabase **session pooler** URL using
  the `echo_gate_app` role (`postgresql+psycopg://echo_gate_app.[PROJECT-REF]:[APP-PASSWORD]@aws-[INDEX]-[REGION].pooler.supabase.com:5432/postgres?sslmode=require`).
- `SUPABASE_URL` — `https://<ref>.supabase.co`.
- `CORS_ORIGINS` — Vercel production origin (and any preview/local origins),
  comma-separated, for example `https://your-app.vercel.app`.
- Provider keys: set only the providers you use.

The Blueprint already supplies the non-secret minimal-profile defaults:

```dotenv
PYTHON_ENV=production
PROJECT_NAME=echo-gate

CACHE_MODE=disabled
ENABLED_SURFACES=health,models,chat,anthropic,api_keys
ALLOW_ANONYMOUS=false
SUPABASE_AUTH_ENABLED=true
SUPABASE_JWT_AUDIENCE=authenticated
SUPABASE_JWT_ALGORITHMS=ES256,RS256
ANONYMOUS_ALLOWED_PROVIDERS=groq,openrouter

USE_REDIS_EXACT_MATCHING=false
USE_QDRANT_EXACT_MATCHING=false
USE_QDRANT_SEMANTIC_MATCHING=false
OTEL_ENABLED=false
EVENTS_ENABLED=false
TELEMETRY_ENABLED=false
PROMPT_OPTIMIZATION_ENABLED=false
CACHE_AUDIT_ENABLED=false

DB_POOL_SIZE=2
DB_MAX_OVERFLOW=2
DB_POOL_TIMEOUT=10
DB_POOL_RECYCLE=300
DB_POOL_PRE_PING=true

LLM_PROVIDER_TIMEOUT_SECONDS=15.0
HTTP_CLIENT_TIMEOUT_SECONDS=120.0
LLM_MAX_RETRIES=0
```

Leave `INFERENCE_BASE_URL` unset and do not set `REDIS_URL` or `QDRANT_URL` for
the minimal profile. See the full variable table in §5.

### 3.3 Render free-tier caveats

- **750 shared workspace instance-hours/month.** Render's free instance-hours
  are pooled at the workspace level and shared by **all** free web services in
  that workspace, not per service. One always-awake backend consumes most of
  the pool; adding a second backend can exhaust it and suspend services. Keep
  one free API service per workspace unless you cancel others.
- **15-minute spin-down / 30–60 s cold start.** Free web services spin down
  after 15 minutes without inbound traffic. The first request after idle pays a
  30–60 s cold start. Use `curl --max-time 90` in scripts and tell the web UI
  user the first request may be slow.
- **512 MB RAM.** The container has 512 MB RAM and 0.1 CPU. That is why
  `CACHE_MODE=disabled` and `DB_POOL_SIZE=2` matter:
  - `CACHE_MODE=disabled` skips constructing/loading the embedding, Qdrant,
    reranker, intent classifier, judge, and shadow-cache paths and skips the
    inference health verification, keeping the Python process lean and start-up
    fast enough for the free CPU.
  - `DB_POOL_SIZE=2` with `DB_MAX_OVERFLOW=2` caps each process at 4
    connections (2 persistent + 2 overflow). That stays under Supabase's free
    session-pooler limits and avoids per-connection memory overhead on both
    the container and Postgres.
- **Ephemeral filesystem.** No local state is needed; uploads, logs, and
  cache files must not be expected to survive a redeploy.
- **No shell / one-off jobs.** Run Alembic from your machine (§2).

---

## 4. Railway setup (`railway.json` + dashboard/IaC)

### 4.1 Create the service

1. In Railway, create a project from the `echo-gate` repository.
2. Source root is the repository root (the `Dockerfile` is at the root).
3. Select the branch you want to deploy (`staging` for parity with Render).
4. Configure the service to mirror [`railway.json`](../../railway.json):
   - Builder: **Dockerfile**, path `Dockerfile`
   - Health check path: `/live`
   - Health check timeout: `60`
   - Restart policy: `ON_FAILURE`, max `3` retries
5. Add environment variables from §5 (same values as Render; set `CORS_ORIGINS`
   to the Vercel origin and `DATABASE_URL`/`DATABASE_URL_READ` to the Supabase
   session pooler).
6. Do **not** add a volume, worker, Redis, Qdrant, or Railway Postgres.

> **Config as Code deprecation.** Railway has deprecated Config as Code
> (`railway.json` / `railway.toml`) in favor of its IaC/dashboard settings.
> Treat the root [`railway.json`](../../railway.json) as a
> compatibility/reference artifact: mirror the builder, Dockerfile path, health
> check, and restart policy in the Railway dashboard or in Railway's IaC
> configuration so a future change to the file does not silently stop applying.

Railway injects `PORT` as well, so the Dockerfile command works unchanged.

### 4.2 Railway free-tier caveats

- **$1/month recurring credit after the trial.** The one-time trial credit is
  not repeated; after it ends, the free plan continues with a **$1/month
  recurring usage credit** (1 project, 3 services, 0.5 GB RAM). $1 is easy to
  exhaust with an always-on API, so watch usage and expect the service to stop
  or sleep when the credit runs out.
- **Sleep and cold starts.** Services sleep after idle time (roughly 5–10
  minutes) with cold starts similar to Render's 30–60 s.
- Keep the same small pool (`DB_POOL_SIZE=2`) and `CACHE_MODE=disabled`; the
  memory budget is 0.5 GB, comparable to Render's 512 MB.
- Railway is a fallback rather than the recommendation for a long-lived free
  API because the credit is small and the sleep window is more aggressive.

---

## 5. Shared environment variable table

| Variable                                                                                   | Value / example                                                                                                          | Notes                                                                                                                               |
| ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------- |
| `PYTHON_ENV`                                                                               | `production`                                                                                                             | Required; enables production defaults.                                                                                              |
| `PROJECT_NAME`                                                                             | `echo-gate`                                                                                                              | Cosmetic/telemetry scope.                                                                                                           |
| `PORT`                                                                                     | injected by host                                                                                                         | Do not set manually; Dockerfile binds `${PORT:-8000}`.                                                                              |
| `CACHE_MODE`                                                                               | `disabled`                                                                                                               | Required for this profile; disables Redis/Qdrant/inference/rerank paths.                                                            |
| `ENABLED_SURFACES`                                                                         | `health,models,chat,anthropic,api_keys`                                                                                  | **Include `api_keys` when using `web/`** (see §6). Use `health,models,chat,anthropic` only for an API-only deployment.              |
| `ALLOW_ANONYMOUS`                                                                          | `false`                                                                                                                  | Rejects keyless chat/model calls with `401`.                                                                                        |
| `SUPABASE_AUTH_ENABLED`                                                                    | `true`                                                                                                                   | Enables Supabase JWT verification for `web/` users.                                                                                 |
| `SUPABASE_URL`                                                                             | `https://<ref>.supabase.co`                                                                                              | Secret/dashboard value; derives JWKS URL.                                                                                           |
| `SUPABASE_JWT_AUDIENCE`                                                                    | `authenticated`                                                                                                          | Matches Supabase Auth tokens.                                                                                                       |
| `SUPABASE_JWT_ALGORITHMS`                                                                  | `ES256,RS256`                                                                                                            | Matches Supabase signing keys.                                                                                                      |
| `ANONYMOUS_ALLOWED_PROVIDERS`                                                              | `groq,openrouter`                                                                                                        | Providers keyless web visitors may use; logged-in users get all configured providers.                                               |
| `USE_REDIS_EXACT_MATCHING`                                                                 | `false`                                                                                                                  | No Redis in this profile.                                                                                                           |
| `USE_QDRANT_EXACT_MATCHING`                                                                | `false`                                                                                                                  | No Qdrant in this profile.                                                                                                          |
| `USE_QDRANT_SEMANTIC_MATCHING`                                                             | `false`                                                                                                                  | No Qdrant in this profile.                                                                                                          |
| `OTEL_ENABLED`, `EVENTS_ENABLED`, `TELEMETRY_ENABLED`                                      | `false`                                                                                                                  | Disable optional telemetry exporters.                                                                                               |
| `PROMPT_OPTIMIZATION_ENABLED`, `CACHE_AUDIT_ENABLED`                                       | `false`                                                                                                                  | Cache-only features are off.                                                                                                        |
| `DATABASE_URL`                                                                             | `postgresql+psycopg://echo_gate_app.<ref>:<password>@aws-<n>-<region>.pooler.supabase.com:5432/postgres?sslmode=require` | Secret; use the Supabase **session pooler** and non-owner app role, not `postgres`. Percent-encode reserved characters.             |
| `DATABASE_URL_READ`                                                                        | same as `DATABASE_URL`                                                                                                   | Secret; read connection.                                                                                                            |
| `DB_POOL_SIZE`                                                                             | `2`                                                                                                                      | Keep small for 512 MB RAM / 0.5 GB RAM and Supabase pooler limits.                                                                  |
| `DB_MAX_OVERFLOW`                                                                          | `2`                                                                                                                      | Caps total connections per process at 4.                                                                                            |
| `DB_POOL_TIMEOUT`                                                                          | `10`                                                                                                                     | Seconds to wait for a connection.                                                                                                   |
| `DB_POOL_RECYCLE`                                                                          | `300`                                                                                                                    | Recycle pooler connections before idle timeouts.                                                                                    |
| `DB_POOL_PRE_PING`                                                                         | `true`                                                                                                                   | Detect stale pooler connections.                                                                                                    |
| `LLM_PROVIDER_TIMEOUT_SECONDS`                                                             | `15.0`                                                                                                                   | Upstream timeout.                                                                                                                   |
| `HTTP_CLIENT_TIMEOUT_SECONDS`                                                              | `120.0`                                                                                                                  | HTTP client timeout.                                                                                                                |
| `LLM_MAX_RETRIES`                                                                          | `0`                                                                                                                      | Avoid retry amplification on free CPU.                                                                                              |
| `CORS_ORIGINS`                                                                             | `https://your-app.vercel.app`                                                                                            | Secret/dashboard value; comma-separated allowed browser origins. Include Vercel preview/local origins if needed, no trailing slash. |
| `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `CLAUDE_API_KEY` | provider secrets                                                                                                         | Set at least one. Never commit.                                                                                                     |

Do **not** set `MIGRATION_DATABASE_URL`, `INFERENCE_BASE_URL`, `REDIS_URL`, or
`QDRANT_URL` on either host for this profile. Do **not** commit any secret.

---

## 6. Connecting the Vercel `web/` frontend

The web app must be able to discover its user and manage API keys, so the API
instances that serve `web/` should mount the `api_keys` surface:

```dotenv
ENABLED_SURFACES=health,models,chat,anthropic,api_keys
```

`api_keys` mounts `/api/v1/user/me`, `/api/v1/user/api-keys` (create/rotate/
revoke keys for the settings page), and the org/admin key routes. Without it,
those paths return `404` and the `web/` settings page cannot provision keys.
The Blueprint in [`render.yaml`](../../render.yaml) already includes it.

Reconnection steps:

1. **Vercel → `web/` project → Settings → Environment Variables:** set
   `NEXT_PUBLIC_API_BASE_URL` to the API base URL for the host you chose:
   - Render: `https://<service>.onrender.com` (for example
     `https://echo-gate-api.onrender.com`)
   - Railway: `https://<service>.up.railway.app` (copy the generated public
     domain from the Railway service's **Settings → Networking → Public
     Networking**)
2. **API host env:** set `CORS_ORIGINS` to the Vercel origin(s), for example:

   ```dotenv
   CORS_ORIGINS=https://your-app.vercel.app,http://localhost:3000
   ```

   Keep the backend's Supabase/JWT variables (`SUPABASE_AUTH_ENABLED=true`,
   `SUPABASE_URL`, `SUPABASE_JWT_AUDIENCE`, `SUPABASE_JWT_ALGORITHMS`,
   `ANONYMOUS_ALLOWED_PROVIDERS=groq,openrouter`) and the `api_keys` surface in
   `ENABLED_SURFACES`. Redeploy or restart the API service so env changes apply.

3. **Vercel:** trigger a **Redeploy** of `web/`. `NEXT_PUBLIC_*` variables are
   inlined at build time, so changing `NEXT_PUBLIC_API_BASE_URL` without a
   redeploy has no effect.
4. **Supabase Auth URLs:** ensure the Vercel origin is configured as described
   in [`vercel.md` §3](./vercel.md#3-supabase-auth-url-configuration).
5. **Verify in the browser:** sign in, open `/settings`, confirm
   `/api/v1/user/me` loads and API key create/rotate/revoke works. If requests
   fail with CORS errors, confirm `CORS_ORIGINS` exactly matches the browser
   origin (scheme + host, no trailing slash).

---

## 7. Free-tier caveats to plan around

- **Render instance-hours are workspace-shared.** The 750 hours/month are not
  per service. Multiple backends in one workspace can exhaust the pool and
  suspend services; keep one free API backend per workspace or consolidate.
- **Render spin-down.** 15 minutes idle → next request pays a 30–60 s cold
  start. Render's health check stays on `/live` (no DB dependency).
- **Memory limits.** Render gives 512 MB RAM; Railway gives 0.5 GB. Keep
  `CACHE_MODE=disabled` so cache/inference services are never constructed, and
  `DB_POOL_SIZE=2` (plus `DB_MAX_OVERFLOW=2`) so Postgres connections stay
  within Supabase's free session-pooler limits and memory budget.
- **Railway recurring credit.** After the trial, Railway free provides a
  **$1/month recurring credit**; usage beyond it stops/sleeps the service.
  Treat Railway as a fallback and monitor credit consumption.
- **Supabase 7-day pause.** A free Supabase project pauses after about 7 days
  without database activity. Normal keyed traffic keeps it awake
  (API-key resolution, quota/usage writes). For a quiet deployment, schedule a
  **daily `GET /ready`** from an external cron/Actions scheduler; `/ready` probes
  Postgres, so it counts as activity and prevents the pause. A daily ping keeps
  Supabase active but does **not** stop Render/Railway from spinning down the
  API between requests.
- **Paused Supabase symptoms.** `/live` stays `200`, `/ready` fails (`503`), and
  keyed requests return `401` until the Supabase project is resumed.
- **First `/ready` after a cold start** can exceed the 1 s DB probe timeout and
  return `503`; treat a single failure as retryable. Keep health checks on
  `/live`.
- **`api_keys` surface.** If `web/` is used, keep `api_keys` in
  `ENABLED_SURFACES` or the settings/key-management routes disappear (`404`).

---

## 8. Smoke tests

Replace `BASE` with the Render (`https://<service>.onrender.com`) or Railway
(`https://<service>.up.railway.app`) hostname, and `KEY` with the plaintext
`eg_...` key whose SHA-256 hash is in `api_keys`. Never paste real keys into
shared logs or docs.

```bash
BASE=https://echo-gate-api.onrender.com   # or https://<service>.up.railway.app
KEY=eg_...                                 # plaintext key created for this deployment

# 1. Liveness — no DB touch; 200 while the process is up.
curl -fsS --max-time 90 -o /dev/null -w '/live %{http_code}\n' "$BASE/live"

# 2. Readiness — probes Postgres; 200 only when Supabase is reachable/unpaused.
curl -fsS --max-time 90 -o /dev/null -w '/ready %{http_code}\n' "$BASE/ready"

# 3. Model discovery with an API key.
curl -fsS --max-time 90 "$BASE/v1/models" -H "X-API-Key: $KEY"

# 4. Keyless chat must be rejected with 401 (ALLOW_ANONYMOUS=false).
curl -s --max-time 90 -o /dev/null -w '%{http_code}\n' \
  -X POST "$BASE/api/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{"model":"gemini-3.1-flash-lite","messages":[{"role":"user","content":"hi"}]}'
# expected: 401
```

Expected results:

- `/live` → `200`.
- `/ready` → `200` once Supabase and the `echo_gate_app` role are reachable and
  the project is not paused.
- `/v1/models` → `200` JSON listing only configured/available models.
- Keyless chat → `401`; a request with `-H "X-API-Key: $KEY"` proceeds to the
  provider.
- Optional surface check: disabled surfaces (`/api/v1/analytics`,
  `/api/v1/gateway-requests`, `/api/v1/chat/completions/semantic-search`) return
  `404`.

The first request after idle may take 30–60 s while the free instance boots;
`--max-time 90` avoids a false failure. `/ready` may return `503` on its first
probe while the pooler reconnects — retry once before treating it as down.

---

## 9. Related guides

- [`llm-only-free-tier.md`](./llm-only-free-tier.md) — full minimal-profile
  rationale, Supabase setup/migrations, API key hashing, and broader smoke
  tests.
- [`vercel.md`](./vercel.md) — Vercel `web/` setup, Supabase Auth URLs, and
  backend reconnection.
- [`../CONFIGURATION.md`](../CONFIGURATION.md) — `CACHE_MODE`, pooling, and
  environment configuration reference.
- [`../ENV_VARS.md`](../ENV_VARS.md) — generated index of every environment
  variable.

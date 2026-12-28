# Development

## Prerequisites

- Python **3.11+** and [Poetry](https://python-poetry.org/)
- Node.js 20+ (for `web/`)
- [`uv`](https://docs.astral.sh/uv/) for the host-native `inference-platform/`
  environment
- Docker + Docker Compose (Postgres, Redis, Qdrant, and both Docker workflows)
- Ollama on `:11434` if you use local models or the default intent classifier /
  embedding setup

## First-time setup

```bash
# 1. Environment file
cp api/app/.env.example api/app/.env.development       # then edit keys/URLs

# 2. Infrastructure (Postgres, Redis, Qdrant) — loopback-only host ports
#    127.0.0.1:5432 / 6379 / 6333 (override with POSTGRES_HOST_PORT,
#    REDIS_HOST_PORT, QDRANT_HOST_PORT if another app needs the defaults)
docker network inspect echo-gate-net >/dev/null 2>&1 || docker network create echo-gate-net
docker compose --profile core -f deploy/compose/docker-compose.yml up -d postgres redis qdrant

# 3. Backend dependencies
poetry install

# 4. Schema (creates tables, the app role, and RLS policies) via the OWNER creds
poetry run alembic upgrade head

# 5. Inference for host-native API runs (see "Shared inference platform" below):
(cd inference-platform && uv sync && ./dev/serve.sh)   # :7997, or use ./dev.sh

# 6. Create an API key (after the API is running; host-native gateway)
curl -X POST http://localhost:8000/api/v1/admin/api-keys/ \
  -H "Content-Type: application/json" \
  -d '{"name": "local-dev", "tenant_id": "acme", "user_id": "dev"}'
```

For the all-Docker stack, `./setup.sh` brings everything up (including the
`echo-gate-inference` container) and prints the admin key; the gateway and UI
are then reachable from the host at `http://localhost:8000` and
`http://localhost:3000` because all published ports are loopback-only.

Remember: the cache is off by default (`CACHE_MODE` derives to `disabled` when it
is unset and no `USE_*` flag is `"true"`). Set `CACHE_MODE=active` plus
`USE_REDIS_EXACT_MATCHING=true`, `USE_QDRANT_EXACT_MATCHING=true`, and
`USE_QDRANT_SEMANTIC_MATCHING=true` in the env file to exercise serving from the
cache, or `CACHE_MODE=shadow` to build the corpus and collect readiness telemetry
while every request is still answered by the provider. See
[CONFIGURATION.md](CONFIGURATION.md).

## Running

```bash
# API only (PYTHON_ENV=development loads api/app/.env.development before imports)
PYTHON_ENV=development poetry run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# API + UI together (dev.sh defaults PYTHON_ENV=development and uses the same file).
# Inference runs on the host via `uv` by default so macOS uses Metal (MPS).
./dev.sh

# Use the containerized inference server instead (container: echo-gate-inference,
# CPU-only on macOS; exposes 127.0.0.1:7997):
./dev.sh --docker-inference          # or DEV_INFERENCE=docker ./dev.sh

# If an inference engine is already healthy at :7997 (host or container), dev.sh
# reuses it instead of starting another process.

# Celery worker
poetry run celery -A app.worker.celery_app worker --loglevel=info

# Celery beat (scheduled tasks; also started by the `celery_beat`
# docker-compose service)
poetry run celery -A app.worker.celery_app beat --loglevel=info

# UI only
cd web && npm install && npm run dev   # http://localhost:3000
```

Interactive API docs: `http://localhost:8000/docs` for host-native runs, or
`http://echo-gate:8000/docs` from another container on the stack's network
(`echo-gate-net` in production, `echo-gate-dev-net` in development).

### Shared inference platform (required)

Dense embeddings, reranking, relevance, and NLI are served by
`inference-platform/` over HTTP. The gateway has no in-process model path and does
not install torch: start the engine before the API, or startup fails with
`InferenceConfigError`. See its [README](../inference-platform/README.md); the
short version:

```bash
cd inference-platform
uv sync                             # own dependency root (uv, not the gateway's Poetry env)
./dev/serve.sh                      # http://localhost:7997, runs on the host
```

Deploying it as a container (`echo-gate-inference`, CPU-only native server):

```bash
docker network inspect echo-gate-net >/dev/null 2>&1 || docker network create echo-gate-net
docker compose -f inference-platform/deploy/compose/inference-native.yml up -d --build
# container: echo-gate-inference, volume: inference-models, host port: 127.0.0.1:7997
docker compose -f inference-platform/deploy/compose/inference-native.yml logs -f inference
helm template inference-platform/deploy/helm/inference-platform   # Kubernetes chart
```

Then set `INFERENCE_BASE_URL=http://localhost:7997` in `api/app/.env.development`
for a host-native gateway talking to either the host process or the
loopback-published container (`http://host.docker.internal:7997` if the API runs
in a container and the engine is on the host). In the production Compose stack
the gateway uses `http://inference:7997` over `echo-gate-net`; the development
Compose stack includes its own `inference` service (container
`echo-gate-dev-inference`) on `echo-gate-dev-net` at the same address. `dev.sh`
starts and reuses the engine, API, and UI together on the host.

Run it natively rather than in a container on macOS: a Linux container has no
Metal, so containerizing forfeits the GPU for the small models. `evals/check.py`
is the drift guard — it fails on a swapped model, an inverted NLI label order, or
a changed score scale:

```bash
INFERENCE_BASE_URL=http://localhost:7997 uv run --project inference-platform \
  python evals/check.py
```

### Docker Environments: Development vs Production

Echo Gate provides dedicated Docker configurations for local development (with hot reload) and production. Every published port is bound to loopback (`127.0.0.1`, overridable with `GATEWAY_HOST_PORT` 8000, `WEB_HOST_PORT` 3000, `POSTGRES_HOST_PORT` 5432, `REDIS_HOST_PORT` 6379, `QDRANT_HOST_PORT` 6333, `INFERENCE_HOST_PORT` 7997) so the browser, host-native uvicorn/Alembic, and tests can reach the stack at `localhost` without exposing ports externally. The development stack is self-contained and includes a CPU `inference` service (`echo-gate-dev-inference`); the production stack keeps the shared inference platform as a separate compose project (`echo-gate-inference` on `echo-gate-net`). Development uses the project-scoped `echo-gate-dev-net`, so the two setups never share service aliases. Because both stacks default to the same loopback ports, run one stack at a time unless you override the host ports:

| Target          | Compose File                                                  | Backend Dockerfile | Web Dockerfile       | Features                                                                                                                                                                                      |
| --------------- | ------------------------------------------------------------- | ------------------ | -------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Development** | `docker-compose.dev.yml`                                      | `Dockerfile.dev`   | `web/Dockerfile.dev` | Includes CPU `inference`, Postgres, Redis, Qdrant, gateway, Celery, and UI. Host bind mounts, `uvicorn --reload`, `watchfiles` restarting Celery, Next.js Fast Refresh, isolated volumes (`postgres_dev_data`, `qdrant_dev_data`, `inference_dev_models`). |
| **Production**  | `docker-compose.yml` (or `deploy/compose/docker-compose.yml`) | `Dockerfile`       | `web/Dockerfile`     | Multi-stage slim builds, baked-in artifacts, no dev tools, standard `celery` and `uvicorn` production commands.                                                                               |

#### Running the Development Environment (Hot Reload)

```bash
# The dev network `echo-gate-dev-net` is created automatically by Compose.
# Starts inference, infra, gateway, Celery workers, and UI with live reload.
docker compose -f docker-compose.dev.yml up --build
# Open http://localhost:3000 (UI) and http://localhost:8000/docs (gateway).

# Run database migrations in dev (container env already points at the postgres service).
docker compose -f docker-compose.dev.yml run --rm echo-gate alembic upgrade head
```

First build of the inference image downloads the CPU PyTorch/Transformers stack
(~2 GB); the model weights are cached in `inference_dev_models` on first start.
On Apple Silicon, host-native inference (`./dev.sh`) is faster because the CPU
container cannot use Metal.

- Postgres-backed tests can run from the host against `localhost:5432` while the
  stack's Postgres is up (the loopback-bound port; override with
  `POSTGRES_HOST_PORT` if needed) and migrations have been applied.
- Any change to `api/` on your host instantly reloads FastAPI (`uvicorn --reload`).
- Any `.py` change automatically restarts the Celery worker process via `watchfiles`.
- Any edit to `web/` immediately updates the frontend in the browser via Next.js Fast Refresh.
- You can also run with native Docker Compose Watch: `docker compose -f docker-compose.dev.yml watch`.
- **Shared local env:** host-native `uvicorn`/`dev.sh` and the Docker dev stack both
  use `api/app/.env.development` (`PYTHON_ENV=development`). The dev compose bind-mounts
  `api/` (including `api/app/.env.development`) and loads it through `env_file`; only
  container-network hostnames are overridden in compose `environment`. No second
  `.env` copy is needed for the container. Production compose reads, in order,
  `deploy/compose/.env`, `api/app/.env`, then `api/app/.env.development` when present
  (later file wins), while keeping its service-hostname overrides.

#### Running Production Compose

```bash
# Full bring-up: starts `echo-gate-inference` (separate compose project), then
# infra + gateway + workers + UI, runs migrations, and creates an admin key.
./setup.sh

# Or directly with Docker Compose (start inference first; see above)
docker compose --profile core --profile ui up -d --build
```

The gateway is published on `127.0.0.1:8000` and the UI on `127.0.0.1:3000`.
The web image bakes `NEXT_PUBLIC_*` variables at build time; pass Supabase values
with `docker compose --env-file web/.env --profile ui --profile core up -d --build`
(or export them) so the image includes your auth configuration. The browser calls
the gateway at `http://localhost:8000` by default; override
`NEXT_PUBLIC_API_BASE_URL` (and rebuild the web image) for another origin.

### Container image

```bash
docker build -t echo-gate-api .     # 0.71GB
```

The build exports `poetry.lock` into a fresh venv rather than copying poetry's own
venv: the console scripts in a poetry-created venv carry absolute shebangs
pointing at poetry's cache path, which does not exist in the runtime image. Sparse
BM25 is still baked in (it stays local), staged into a fixed directory and pinned
with `BM25_MODEL_PATH`. There is no `local-models` build arg any more: the image
cannot carry torch, because the code no longer has a path that would use it.

## Tests

```bash
poetry run pytest                 # config in pyproject.toml: asyncio_mode=auto, testpaths=tests
poetry run python -m compileall app   # syntax/import sanity check
```

Existing suites:

| File                                      | Covers                                                                                                                                                                                                                 |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `api/app/modules/*/*/tests/` (co-located) | Per-module unit tests: router resilience, cache-write failure isolation, intent-classifier degradation, conversation cache hit, quota concurrency, analytics aggregation, cost estimation, retention policy, and more. |
| `tests/integration/`                      | End-to-end tests: streaming support, shadow cache, anonymous rate limiting, RLS, chat auth, tools support. (Some need a live Postgres.)                                                                                |
| `tests/datasets/prompt_dataset.py`        | The labelled prompt dataset used by runners and calibration.                                                                                                                                                           |
| `tests/contract/test_openapi_snapshot.py` | API contract gate (see below).                                                                                                                                                                                         |

### API contract snapshot

`tests/contract/test_openapi_snapshot.py` compares `app.openapi()` against the committed
`tests/contract/snapshots/openapi.json`. Any structural API change makes the test fail and
regenerates the snapshot so the change appears in `git diff`; the failure report
classifies additions (safe) versus removals/modifications (breaking). When you
intentionally change the API, review the diff, confirm additions are additive, and
commit the regenerated snapshot. To discard an accidental run,
`git checkout -- tests/contract/snapshots/openapi.json`.

Many tests import `app.main`, so they need the same env the app does; integration
tests (`tests/integration/test_rls.py`) need the live infrastructure and the non-owner app role.

## Migrations

There is currently a single baseline revision. When models change:

```bash
# Author a new revision (owner DB URL is used by alembic)
poetry run alembic revision --autogenerate -m "add <table>"
poetry run alembic upgrade head
```

The baseline provisions the `echo_gate_app` role and enables RLS on the tenant,
user, and quota tables. If you add a tenant-scoped table, add matching RLS
enable/policy statements to the migration — mirror the existing `_TENANT_POLICY`,
`_QUOTA_POLICY`, and `_USER_POLICY` templates in
`alembic/versions/3f9c1a7b2d40_baseline_postgres_rls.py`. For a schema change that
alters the API, also regenerate the OpenAPI snapshot (above).

## Embedding model upgrades

Dense vectors from different models are not comparable, so a model swap is a
new collection plus a switchover, never an in-place rewrite. The gateway filters
Qdrant on `embedding_model` / `embedding_version`, so old points are quarantined
rather than mixed: a warm cache simply goes cold until the corpus is migrated.

1. **Serve the new model.** Point `inference-platform/models.lock.yaml` at the
   new checkpoint, restart the engine, then set `EMBEDDING_MODEL_NAME` (and
   `EMBEDDING_VERSION`, `SPARSE_EMBEDDING_VERSION` if the tokenizer changed) to
   match. `InferenceClient.verify()` refuses to boot on a mismatch; that is the
   guard working, not a bug. A dimension change also requires a new collection
   (`dim` is fixed at creation).
2. **Plan the migration** (reads the source, writes nothing):

   ```bash
   poetry run python -m app.scripts.migrate_embeddings --dry-run
   ```

   `--source` defaults to `QDRANT_COLLECTION_NAME`; `--target` defaults to
   `<source>_v2`.

3. **Seed the expensive entries first** (optional, for a large corpus).
   Retention metadata travels with the point, so the entries whose answers cost
   the most are the ones worth warming first:

   ```bash
   poetry run python -m app.scripts.migrate_embeddings --write \
       --min-retention-value 5 --limit 5000
   ```

   Points written before value-aware retention existed have no
   `retention_value` and are skipped by this filter; migrate them in the full
   run.

4. **Migrate the rest**:

   ```bash
   poetry run python -m app.scripts.migrate_embeddings --write
   ```

   Points are scrolled in `--batch-size` batches (default 128), dense vectors
   are re-embedded by the inference engine one batch per field, and sparse BM25
   vectors are copied verbatim (the tokenizer did not change). The target is
   created through `LlmCacheCollectionService`, so its vectors, quantization,
   and payload indexes match what the gateway writes at request time. The
   re-run is idempotent: points keep their ids, and an interrupted run can be
   restarted with `--limit`/`--min-retention-value` to fill in the remainder.

5. **Switch over without downtime**: set `QDRANT_COLLECTION_NAME=<target>` and
   restart the gateway (or roll the deployment). Between the migration and the
   restart the old collection keeps serving; after it, the new one does.
6. **Drop the old collection** once the cache is warm and trace errors are
   flat — `python -m app.scripts.wipe_qdrant` drops the default name, so drop a
   renamed collection through the Qdrant API/console.

The migration never touches Redis: exact-cache entries hold responses, not
vectors, so they stay valid across the swap (and expire on their own schedule).

## Utility scripts

| Script                                      | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `api/app/scripts/create_admin_key.py`       | **The only way to mint an admin API key.** Subcommands `create --name --scopes [--expires-in-days]`, `list`, `revoke --id`. Prints the plaintext (`ega_...`) once. Run with `PYTHON_ENV=development`.                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `api/app/scripts/run_tests.py`              | Sends the `TEST_DATASET` prompts to the gateway and writes `run_test_results.csv`. Env: `ECHO_GATE_URL`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `api/app/scripts/seed_prompts.py`           | Seeds prompts and checks cache-threshold behavior; writes `send_prompt_results.csv`. Env: `ECHO_GATE_URL`, `ECHO_GATE_RESULTS_CSV`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `api/app/scripts/migrate_embeddings.py`     | Re-embeds points between collections (`QDRANT_COLLECTION_NAME` → `<source>_v2`) through the inference engine. Flags: `--source`, `--target`, `--write`, `--dry-run`, `--batch-size`, `--limit`, `--min-retention-value`. See [Embedding model upgrades](#embedding-model-upgrades).                                                                                                                                                                                                                                                                                                                                                      |
| `tests/datasets/prompt_dataset.py`          | The labelled prompt dataset (canonical id + `expected_match`) used by the runners. `api/app/scripts/test_dataset.py` re-exports it for legacy imports.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `api/app/scripts/calibrate_reranker.py`     | Sweeps acceptance thresholds and writes `reranker_calibration.{csv,json}` with precision/recall/F1 and a recommended threshold. `--source static` (default) replays `TEST_DATASET` through `RerankerService` offline (no Redis/Qdrant/API, needs the inference engine); `--source audit` reads live `cache_evaluations` ground truth through `task_db_session` (system RLS, no inference engine) and adds a per-intent conformal recommendation matching `calibrate_intent_thresholds`. Flags: `--limit`, `--max-candidates`, `--scoring-mode`, `--score-source`, `--intent`, `--model`, `--alpha`, `--moderate-alpha`, `--min-samples`. |
| `api/app/scripts/inspect_semantic_cache.py` | Read-only report over `gateway_requests.score_breakdown` (offline sweeps cannot exercise the intent/metadata factors). Flags near-boundary rejections: candidates whose `base_score` cleared the intent's high threshold but whose bounded factors dropped the final score below it, with per-field `metadata_comparisons`. Flags: `--limit`, `--boundary-margin`, `--json`. Run with `PYTHON_ENV=development` so the DB URL is loaded.                                                                                                                                                                                                        |
| `api/app/scripts/create_qdrant.py`          | Re-initializes the Qdrant collection via the DI container.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `api/app/scripts/check_qdrant.py`           | Scrolls the first 5 points to inspect scope/tenant/user.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `api/app/scripts/wipe_qdrant.py`            | Drops the `embeddings_multivector` collection.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |

## Documentation checks

Three stdlib-only scripts keep the docs honest. CI runs them in the `docs` job
(no dependencies to install), and they work locally the same way:

| Command | Fails when | Fix |
| --- | --- | --- |
| `python scripts/check_doc_capabilities.py` | a capability in `docs/capability-evidence.json` no longer points at a real README heading, symbol, or test file | update the registry or the thing it points at |
| `python scripts/check_doc_links.py` | a relative link target is missing, or a `#anchor` matches no heading or `<a id>` | fix the link, the path, or the heading |
| `python scripts/gen_env_docs.py --check` | the generated table in `docs/ENV_VARS.md` differs from what `api/app/` reads | run `python scripts/gen_env_docs.py` and commit the result |

Anchor slugs follow GitHub's rules: lowercase, punctuation stripped, spaces to
hyphens, `-1`-suffixed duplicates. `docs/ENV_VARS.md` is generated — never edit its
table by hand — while the prose around it is hand-written.

## UI

`web/` is a separate Next.js 16 app. Read `web/AGENTS.md` (and the installed Next.js
docs under `web/node_modules/next/dist/docs/`) before editing. Key facts:

- Pages: `/` (chat playground), `/traces`, `/traces/[id]`, `/analytics`, `/quota`
  (admin; needs an `X-Admin-Key`).
- The API base URL defaults to `http://localhost:8000` and is configurable via
  `NEXT_PUBLIC_API_BASE_URL` at build time (`web/src/lib/api.ts`; see
  `web/.env.example`).

```bash
cd web
npm run lint
npm run build
```

## Conventions

- **Structure:** controllers stay thin; Pydantic models in `*_schema.py`, SQLAlchemy
  models in `*_model.py`, logic in `*_service.py`.
- **Imports:** absolute, rooted at `app` (e.g. `from app.core.config import config`).
- **Async:** use async I/O for provider/network calls; wrap blocking ML/Qdrant work
  with `asyncio.to_thread` and run cache writes/logging as background tasks.
- **Formatting:** Ruff + ruff-format (line length 88, target py311). `.pre-commit-config.yaml`
  runs `ruff --fix` and `ruff-format` on commit. Import order follows isort.
- **Secrets:** never log API keys or full prompt/response payloads unnecessarily.
- **Cache correctness:** when changing the cache, preserve the tenant/model/request
  fields that affect response correctness (see the cache key in
  `_generate_cache_key` and the Qdrant filter in `evaluate_semantic_cache`), and
  ensure a cache miss or unavailable Redis/Qdrant still yields a provider response.
- **New settings:** add to `api/app/core/config.py`; if an operator sets it, add it
  to `api/app/.env.example`, then run `python scripts/gen_env_docs.py` so
  `docs/ENV_VARS.md` stays current.

## Debugging tips

- `GET /api/v1/health/deps` isolates which backing service is unhealthy, and is the
  endpoint to alert on — it never returns 503. Use `/api/v1/health/ready` only for
  the gating question ("can this replica serve correctly?"), which is Postgres alone.
- `POST /api/v1/chat/completions/semantic-search` (and `/exact-search`) exercise the
  cache without a provider call. Both need an admin key with `cache:read`; pass
  `?tenant_id=` to choose the scope (`/cache-save` needs `cache:write`).
- `GET /api/v1/gateway-requests/?search=...` finds a trace; the detail view exposes
  `latency_breakdown` and evaluation scores.
- Correlation IDs (`X-Correlation-ID`/`X-Request-ID`) thread a request through the
  structured logs.

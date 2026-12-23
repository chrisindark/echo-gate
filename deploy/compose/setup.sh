#!/usr/bin/env bash
# Echo Gate self-hosting bring-up.
#
# One command from a fresh clone to a running gateway with the observability
# UI and the first admin key:
#
#   ./deploy/compose/setup.sh                 # core + ui
#   ./deploy/compose/setup.sh --no-ui         # core only
#   ./deploy/compose/setup.sh --name ops --scopes admin:*   # custom admin key
#
# What it does, in order:
#   1. Ensures the shared Docker network exists.
#   2. Starts the inference platform (separate compose project), reusing an
#      existing `inference` container if one is present, and waits for /health
#      from inside its container — the gateway refuses to start without it.
#   3. Brings up the core (+ ui) profile.
#   4. Runs Alembic migrations as the table owner (MIGRATION_DATABASE_URL).
#   5. Creates the first admin key via `python -m app.scripts.create_admin_key create`.
#
# No host ports are published: every service is reachable only from another
# container on the shared network (or via `docker compose exec`).
#
# Everything is idempotent: re-running the script starts what is stopped and
# creates another admin key (the CLI, by design, has no "exists" check).
set -euo pipefail

COMPOSE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${COMPOSE_DIR}/../.." && pwd)"
INFERENCE_COMPOSE="${REPO_ROOT}/inference-platform/deploy/compose/inference-native.yml"
SHARED_NETWORK="echo-gate-net"
INFERENCE_TIMEOUT="${INFERENCE_TIMEOUT:-180}"
COMPOSE_FILE="${COMPOSE_DIR}/docker-compose.yml"
COMPOSE="docker compose -f ${COMPOSE_FILE}"
WITH_UI=true
KEY_NAME="${ADMIN_KEY_NAME:-local-admin}"
KEY_SCOPES="${ADMIN_KEY_SCOPES:-admin:*}"
KEY_EXPIRES="${ADMIN_KEY_EXPIRES_DAYS:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-ui) WITH_UI=false ;;
    --name) KEY_NAME="$2"; shift ;;
    --scopes) KEY_SCOPES="$2"; shift ;;
    --expires-in-days) KEY_EXPIRES="$2"; shift ;;
    -h|--help)
      echo "Usage: $0 [--no-ui] [--name NAME] [--scopes SCOPE1,SCOPE2] [--expires-in-days N]"
      exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
  shift
done

cd "${REPO_ROOT}"

echo "==> [1/5] Ensuring shared Docker network"
if ! docker network inspect "${SHARED_NETWORK}" >/dev/null 2>&1; then
  docker network create "${SHARED_NETWORK}" >/dev/null
fi

echo "==> [2/5] Starting inference platform"
if docker container inspect inference >/dev/null 2>&1; then
  echo "    reusing existing container 'inference'"
  if ! docker network inspect "${SHARED_NETWORK}" --format '{{range .Containers}}{{.Name}} {{end}}' | grep -qw inference; then
    docker network connect "${SHARED_NETWORK}" inference
  fi
  if [[ "$(docker inspect -f '{{.State.Running}}' inference)" != "true" ]]; then
    docker start inference >/dev/null
  fi
  INFERENCE_EXEC=(docker exec -T inference)
  INFERENCE_LOGS="docker logs -f inference"
else
  if [[ ! -f "${INFERENCE_COMPOSE}" ]]; then
    echo "ERROR: inference compose file not found: ${INFERENCE_COMPOSE}" >&2
    exit 1
  fi
  docker compose -f "${INFERENCE_COMPOSE}" up -d --build
  INFERENCE_EXEC=(docker compose -f "${INFERENCE_COMPOSE}" exec -T inference)
  INFERENCE_LOGS="docker compose -f ${INFERENCE_COMPOSE} logs -f inference"
fi

echo "    waiting for inference /health inside its container (up to ${INFERENCE_TIMEOUT}s)..."
deadline=$((SECONDS + INFERENCE_TIMEOUT))
until "${INFERENCE_EXEC[@]}" \
  python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:7997/health', timeout=4).status == 200 else 1)" >/dev/null 2>&1; do
  if (( SECONDS >= deadline )); then
    echo "ERROR: inference platform did not become healthy in ${INFERENCE_TIMEOUT}s." >&2
    echo "       ${INFERENCE_LOGS}" >&2
    exit 1
  fi
  sleep 2
done
echo "    inference platform is up"

echo "==> [3/5] Starting gateway stack"
PROFILES=(--profile core)
if [[ "${WITH_UI}" == "true" ]]; then
  PROFILES+=(--profile ui)
  echo "    profiles: core, ui"
else
  echo "    profiles: core"
fi
${COMPOSE} "${PROFILES[@]}" up -d --build

echo "==> [4/5] Running database migrations"
# Migrations must run as the table owner: RLS policies do not apply to owners,
# which is exactly why the app itself connects as the non-owner echo_gate_app
# role. psycopg-binary is a gateway dependency, so this runs inside the api image.
${COMPOSE} "${PROFILES[@]}" run --rm \
  -e "PYTHON_ENV=production" \
  -e "MIGRATION_DATABASE_URL=postgresql+psycopg://postgres:postgres@postgres:5432/echo_gate" \
  echo-gate alembic upgrade head

echo "==> [5/5] Creating admin API key"
KEY_ARGS=(create --name "${KEY_NAME}" --scopes "${KEY_SCOPES}")
if [[ -n "${KEY_EXPIRES}" ]]; then
  KEY_ARGS+=(--expires-in-days "${KEY_EXPIRES}")
fi
# This is the ONLY way to mint an admin key: there is deliberately no HTTP
# endpoint for it. The plaintext key is printed exactly once by the CLI.
${COMPOSE} "${PROFILES[@]}" run --rm \
  -e "PYTHON_ENV=production" \
  -e "MIGRATION_DATABASE_URL=postgresql+psycopg://postgres:postgres@postgres:5432/echo_gate" \
  echo-gate python -m app.scripts.create_admin_key "${KEY_ARGS[@]}"

echo ""
echo "Echo Gate is up. No host ports are bound; containers on ${SHARED_NETWORK} can reach:"
echo "  Gateway   : http://echo-gate:8000   (health: /api/v1/health/deps)"
echo "  Inference : http://inference:7997"
if [[ "${WITH_UI}" == "true" ]]; then
  echo "  UI        : http://web:3000"
fi
echo ""
echo "Host-side health probe (the gateway image has no curl):"
echo "  docker compose -f ${COMPOSE_FILE} exec -T echo-gate python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/deps').read().decode())\""
echo ""
echo "Save the admin key printed above — it is shown only once."
echo "Then create a tenant API key from a container on ${SHARED_NETWORK}:"
echo "  docker compose -f ${COMPOSE_FILE} exec -T echo-gate python -c \"import urllib.request,json; req=urllib.request.Request('http://127.0.0.1:8000/api/v1/admin/api-keys/', data=json.dumps({'name':'local-dev','tenant_id':'acme','user_id':'dev'}).encode(), headers={'Content-Type':'application/json','X-Admin-Key':'<admin key>'}); print(urllib.request.urlopen(req).read().decode())\""

#!/usr/bin/env bash
# dev.sh - Single-command development runner (host-native API/UI + inference).
#
# Inference runs on the host by default (`uv run inference-platform`) so macOS
# gets Metal (MPS). To run the CPU-only inference container instead:
#
#   ./dev.sh --docker-inference        # or DEV_INFERENCE=docker ./dev.sh
#
# If an inference engine is already healthy at http://127.0.0.1:7997 (for
# example the `echo-gate-inference` container), it is reused and no host process
# is started. The full container stack (infra + inference + API + UI) is:
#
#   docker compose -f docker-compose.dev.yml up --build

set -o pipefail

# Host-native development uses api/app/.env.development (the same file mounted into
# the development container) unless the caller explicitly picks another env.
export PYTHON_ENV="${PYTHON_ENV:-development}"

INFERENCE_URL="http://127.0.0.1:7997"
INFERENCE_HEALTH_URL="${INFERENCE_URL}/health"
INFERENCE_TIMEOUT=120
INFERENCE_MODE="${DEV_INFERENCE:-host}"
INFERENCE_COMPOSE="inference-platform/deploy/compose/inference-native.yml"
INFERENCE_PID=""
STARTED_DOCKER_INFERENCE=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --docker-inference) INFERENCE_MODE=docker ;;
    -h|--help)
      echo "Usage: $0 [--docker-inference]"
      echo "  --docker-inference   start the CPU inference container (echo-gate-inference)"
      echo "  default              start host-native inference (Metal/MPS on macOS)"
      exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
  shift
done

cleanup() {
  local status=$?
  echo "Stopping services..."
  trap - SIGINT SIGTERM EXIT

  if [[ "${STARTED_DOCKER_INFERENCE}" == "true" ]]; then
    docker compose -f "${INFERENCE_COMPOSE}" stop inference >/dev/null 2>&1 || true
  fi

  # Stop all tracked background jobs.
  local pids
  pids="$(jobs -pr || true)"
  if [[ -n "${pids}" ]]; then
    kill ${pids} 2>/dev/null || true
  fi
  wait 2>/dev/null || true

  exit "${status}"
}
trap cleanup EXIT
trap 'exit 130' SIGINT
trap 'exit 143' SIGTERM

# The gateway has no in-process models: dense embeddings, reranking, relevance and
# NLI come from inference-platform over HTTP, and startup fails without it. Start
# it first so the API does not race the engine.
echo "Waiting for inference platform at ${INFERENCE_URL}..."

if curl -fsS "$INFERENCE_HEALTH_URL" >/dev/null 2>&1; then
  echo "Using existing inference platform at ${INFERENCE_URL}."
else
  if [[ "${INFERENCE_MODE}" == "docker" ]]; then
    if ! command -v docker >/dev/null 2>&1; then
      echo "ERROR: docker is required for --docker-inference." >&2
      exit 1
    fi
    echo "Starting containerized inference (container: echo-gate-inference)..."
    docker compose -f "${INFERENCE_COMPOSE}" up -d --build
    STARTED_DOCKER_INFERENCE=true
  else
    if [[ ! -x inference-platform/.venv/bin/python ]]; then
      echo "ERROR: inference-platform/.venv is missing." >&2
      echo "Run: cd inference-platform && uv sync" >&2
      exit 1
    fi
    echo "Starting host-native inference platform (${INFERENCE_URL})..."
    (cd inference-platform && exec ./dev/serve.sh) &
    INFERENCE_PID=$!
  fi

  echo "Waiting for inference platform to become ready..."
  deadline=$((SECONDS + INFERENCE_TIMEOUT))

  until curl -fsS "$INFERENCE_HEALTH_URL" >/dev/null 2>&1; do
    if [[ -n "${INFERENCE_PID}" ]] && ! kill -0 "${INFERENCE_PID}" 2>/dev/null; then
      echo "ERROR: Inference platform exited during startup." >&2
      wait "${INFERENCE_PID}" || true
      exit 1
    fi

    if (( SECONDS >= deadline )); then
      echo "ERROR: Inference platform did not become ready within ${INFERENCE_TIMEOUT}s." >&2
      if [[ "${INFERENCE_MODE}" == "docker" ]]; then
        echo "       docker compose -f ${INFERENCE_COMPOSE} logs inference" >&2
      fi
      exit 1
    fi

    sleep 1
  done
fi

echo "Inference platform is ready."

# Display existing test coverage report if available
if [[ -f .coverage ]]; then
  echo ""
  echo "==================== CURRENT TEST COVERAGE ===================="
  PYTHONPATH=api poetry run coverage report
  PYTHONPATH=api poetry run coverage html 2>/dev/null || true
  echo "==============================================================="
  echo "Coverage UI available at: http://127.0.0.1:8000/coverage"
  echo "==============================================================="
  echo ""
fi

# Only start FastAPI after inference is ready.
echo "Starting EchoGate Backend..."
PYTHONPATH=api poetry run uvicorn app.main:app \
  --host 127.0.0.1 \
  --port 8000 \
  --reload &
API_PID=$!

# Start frontend.
echo "Starting Next.js UI..."
(cd web && npm run dev) &
WEB_PID=$!

wait

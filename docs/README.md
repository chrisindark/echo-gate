# Echo Gate Documentation

This directory is the detailed reference for the Echo Gate LLM gateway. The root
[`README.md`](../README.md) is the quick-start; these files are the deep dive.

| Document                                                             | What it covers                                                                                                                                                      |
| -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [ARCHITECTURE.md](ARCHITECTURE.md)                                   | System components, module map, the full request lifecycle, the multi-level cache pipeline, background workers, and multi-tenant isolation.                          |
| [MULTI_REGION_CACHE_FEDERATION.md](MULTI_REGION_CACHE_FEDERATION.md) | Multi-region cache federation design: local-first read → provider, async replication of high-value entries via Celery, trust boundary, and the Qdrant schema seams. |
| [EXTENSION_SEAMS.md](EXTENSION_SEAMS.md)                             | Open-core extension seams: feature flags, IdentityProvider, MeteringSink, storage factory, and the conditional billing surface.                                     |
| [API_REFERENCE.md](API_REFERENCE.md)                                 | Auth, headers, error behavior, and an index of every operation in the OpenAPI snapshot (schemas live in `/docs`).                                                   |
| [CONFIGURATION.md](CONFIGURATION.md)                                 | How configuration loads, the `CACHE_MODE` contract, inference and retention behavior, and the operational knobs.                                                    |
| [BYOK.md](BYOK.md)                                                   | Per-tenant provider credentials: envelope encryption, precedence, fail-closed behavior, quota/metering, revocation, and residual risks.                             |
| [DATA_MODEL.md](DATA_MODEL.md)                                       | Postgres tables, Row-Level Security policies, and the Qdrant cache collection schema.                                                                               |
| [DEVELOPMENT.md](DEVELOPMENT.md)                                     | Local setup, test/build/lint commands, migrations, scripts, and contribution conventions.                                                                           |
| [limitations.md](limitations.md)                                     | Intentional architectural boundaries, deferred capabilities, and known gaps — the anti-hallucination guardrail for agents.                                          |
| [ROADMAP.md](ROADMAP.md)                                             | Single tracking queue (the only open-work list): active queue, open phases (7, 8, 9 + Phase 4 cloud remainder), cross-cutting items, and model selection.              |
| [ENV_VARS.md](ENV_VARS.md)                                           | Generated index of every environment variable the gateway reads, with type, default, and source module.                                                             |
| [archive/ROADMAP_HISTORY.md](archive/ROADMAP_HISTORY.md)             | Landed feature record and completed phases (0-6), kept for design rationale and defect history. Not a tracking queue — open work lives in ROADMAP.md.                  |

## What Echo Gate is

Echo Gate is an OpenAI-compatible chat-completion gateway. It accepts
`/api/v1/chat/completions` requests and routes them to one of several LLM
providers, but the reason it exists is the **multi-level semantic cache**: instead
of always paying for a model call, it first tries to serve a previous, semantically
equivalent response from Redis and Qdrant, and it verifies that the match is safe
before returning it.

```text
Client (OpenAI-compatible)
        │  POST /api/v1/chat/completions  (X-API-Key)
        ▼
┌─────────────────────────────────────────────────────────────┐
│ Echo Gate (FastAPI)                                          │
│  Redis exact → Qdrant exact → Qdrant fast-path → hybrid RRF  │
│  → intent classification → cross-encoder rerank → confidence  │
│  → provider (Gemini/OpenAI/Groq/OpenRouter/Ollama) or cache  │
└─────────────────────────────────────────────────────────────┘
        │ async background
        ▼
Redis + Qdrant (cache write) · Postgres (trace + usage) · Celery (eval, eviction)
```

## Fast orientation for an agentic harness

- **Entry point:** `api/app/main.py` wires middleware and routers; the interesting
  request path is `api/app/modules/llm/llm_router_service.py::generate_completion`.
- **Cache:** Redis (`api/app/modules/redis/redis_service.py`) plus a Qdrant collection
  named `embeddings_multivector` (`api/app/modules/qdrant/llm_cache_collection_service.py`).
- **Providers:** `api/app/modules/llm/providers/` (one adapter module per upstream);
  `llm_provider_service.py` is the dispatch façade.
- **Persistence:** SQLAlchemy models in `api/app/modules/*/*_model.py`, migrated by
  the single Alembic baseline in `alembic/versions/`.
- **Background work:** `api/app/worker/celery_app.py` and `tasks.py` in the
  `gateway_requests`, `llm_usage`, and `qdrant` modules.
- **UI:** independent Next.js app in `web/` (chat playground, traces, analytics).
- **Known gaps** (documented, not yet fixed) are listed in
  [limitations.md](limitations.md) and
  [ARCHITECTURE.md → Known gaps](ARCHITECTURE.md#known-gaps-and-discrepancies).

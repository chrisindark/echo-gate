# Echo Gate Architectural Decision Records (ADRs)

This directory contains records of significant architectural decisions made during Echo Gate's evolution.

ADRs record decisions; they do not track work. Every ADR's open follow-ups
live as checkboxes in [`docs/ROADMAP.md`](../ROADMAP.md) (the single tracking
queue) — see the Tracking column.

| ADR      | Title                                                                             | Status   | Date       | Tracking                                           |
| :------- | :-------------------------------------------------------------------------------- | :------- | :--------- | :------------------------------------------------- |
| **0001** | [Fail-Open Semantic Caching Policy](0001-fail-open-semantic-cache.md)             | Accepted | 2026-10-15 | — (implemented)                                    |
| **0002** | [Out-of-Process HTTP Inference Platform](0002-http-inference-platform.md)         | Accepted | 2026-10-18 | — (implemented)                                    |
| **0003** | [Postgres RLS Multi-Tenancy](0003-postgres-rls-tenancy.md)                         | Accepted | 2026-10-20 | — (implemented)                                    |
| **0004** | [Optional pgvector Cache Backend (dense + FTS hybrid)](0004-pgvector-cache-backend.md) | Accepted | 2026-11-20 | ROADMAP Phase 9 (dense + hybrid FTS/RRF implemented) |
| **0005** | [Per-Tenant BYOK Provider Credentials](0005-byok-provider-credentials.md)         | Accepted | 2026-11-30 | ROADMAP Phase 8.2 residuals (security review, KEK rotation) |

---
type: minor
area: gateway
breaking: false
---

Add a Postgres-backed idempotency store fallback for deployments without Redis (Redis remains the fast path; SQL failures fail open)

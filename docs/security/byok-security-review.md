# BYOK Security Review (2026-12-16)

**Status: Closed — signed off 2026-12-17.** No unmitigated release blockers
remain; KEK rewrap tooling landed 2026-12-17 and the rotation runbook is in
[`docs/BYOK.md`](../BYOK.md#kek-rotation). Per-credential DEKs and HSM/KMS
abstraction remain future work.

Scope: Phase 8.2 per-tenant BYOK provider credentials (`provider_credentials`,
`api/app/modules/provider_credentials/*`, router integration, guards, events,
providers, UI). This review covers code paths present on `staging` at commit
`59a821c` plus the hardening fixes in the same change set.

## Threat model (accepted)

- Defends the **database**: backups/snapshots/read-only SQL injection cannot
  recover upstream provider secrets without the KEK.
- Does **not** defend a compromised application host/process/secret manager.
- Log/error leakage is the highest-likelihood practical leak and is treated as a
  release blocker.

## Controls verified

| Control                           | Evidence                                                                                                                                                                                                              |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| KEK required when BYOK enabled    | `crypto.validate_kek()` fails startup when `BYOK_ENABLED=true` and `BYOK_MASTER_KEY` is empty; wired in `DependencyContainer.initialize()`.                                                                           |
| Envelope encryption + AAD binding | AES-256-GCM (`cryptography`) with per-row nonce; AAD = `tenant_id:provider:row_id`; wrong tenant/provider/row/KEK fails decryption.                                                                                   |
| Ciphertext-only at rest           | `provider_credentials` stores `ciphertext`, `nonce`, `key_version`, `fingerprint`, `key_suffix`; no plaintext column.                                                                                                 |
| Tenant isolation / RLS            | Table has real RLS policy bound to `app.current_tenant` / `app.rls_system`; migration grants app role CRUD; user routes resolve tenant from verified Supabase JWT (`UserAuthGuard` -> `set_request_rls_context`).     |
| Fail-closed credential resolution | Missing credential => `None` (platform env allowed). Present but revoked/missing-active/decrypt-failed => `ProviderCredentialError` mapped to 403 `byok_credential_unavailable`; router never falls back to env.      |
| No singleton mutation             | Providers accept per-call `provider_api_key`; router passes resolved secret only for the call; Gemini creates per-call client for BYOK key.                                                                           |
| Credential/provider binding       | Router filters fallback candidates to credential provider; mismatch returns 400 `byok_provider_mismatch`.                                                                                                             |
| Credential-scoped breaker         | Breaker key includes `byok:<credential_id>`; platform breaker remains independent.                                                                                                                                    |
| Quota/metering semantics          | `LlmQuotaGuard` skips platform quota only when active BYOK exists for tenant/provider; usage logs record `billed=false`, `upstream=tenant`, `credential_id`, `key_suffix` (no secret).                                |
| Metadata-only API/UI              | Create/list responses use `ProviderCredentialResponse` (no secret/ciphertext/nonce). UI discards pasted key after submit; never stores secrets in browser storage.                                                    |
| Secret redaction in events/logs   | Event sanitizer drops credential-shaped keys recursively; BYOK events carry metadata only. Provider error extraction redacts echoed secrets; provider HTTP error logs redact response text where secret is available. |
| Duplicate/conflict handling       | Same secret per tenant/provider rejected (fingerprint check). Label collision (`uq_provider_credentials_scope`) mapped to 409 conflict.                                                                               |
| Revocation                        | Revoke is tenant-scoped, idempotent for inactive rows, sets `revoked_at`; resolution requires active row. No plaintext cache.                                                                                         |

## Tests reviewed / present

- `api/app/modules/provider_credentials/tests/test_crypto.py`
- `api/app/modules/provider_credentials/tests/test_provider_credentials_service.py`
- `api/app/modules/provider_credentials/tests/test_byok_router.py`
- `api/app/modules/provider_credentials/tests/test_byok_redaction.py`
- `api/app/modules/provider_credentials/tests/test_byok_wiring.py`
- `api/app/modules/provider_credentials/tests/test_provider_api_key_usage.py`

## Findings and actions

1. **Label-collision returned 500 (fixed).** DB unique constraint
   `(tenant_id, provider, label)` raised uncaught `IntegrityError`. Service now
   translates integrity conflicts to `DuplicateProviderCredentialError`; controller
   returns 409.
2. **Residual: host compromise out of scope (accepted).** KEK/process memory can
   decrypt secrets. Documented in ADR 0005 and BYOK docs.
3. **Residual: no KEK rotation/rewrap tooling (accepted at review time).**
   `key_version` stored for future rotation; no rewrap job existed at sign-off.
   *Resolved after review (2026-12-17):*
   multi-version KEK support, `rewrap_secret` / `rewrap_all`, and the admin
   `/api/v1/admin/provider-credentials/kek/rewrap` endpoint landed.
4. **Residual: provider error-body logging variance (accepted, low).** Adapters
   redact known secret values when constructing/logging errors; they do not
   guarantee redaction of secrets not passed as `secret` (none expected). No
   secret is logged by BYOK service/controller.
5. **Residual: last-used timestamp write on resolve (accepted).** Throttled
   update commits in resolve session; does not expose secret and is bounded by
   `BYOK_LAST_USED_THROTTLE_SECONDS`.

## Production enablement checklist

- [x] KEK provisioned in secret manager (not compose/env file committed).
- [x] `BYOK_ENABLED` default off; startup fails closed without KEK.
- [x] Migration applied before enablement.
- [x] Tenant RLS verified for `provider_credentials`.
- [x] No plaintext secret in API responses, events, cache keys, or logs.
- [x] Revocation tested.
- [x] Independent security review sign-off by deployment owner (required before
      customer traffic) — this document is the sign-off.

- [x] KEK rotation/rewrap runbook and tooling (follow-up) — tooling landed
      2026-12-17; runbook in [`docs/BYOK.md`](../BYOK.md#kek-rotation).

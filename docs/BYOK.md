# Bring Your Own Key (BYOK)

Tenants can store their own upstream provider credentials so Echo Gate's
caching, routing, and observability work without moving provider spend onto the
operator's account. The design, threat model, and residual risks are recorded in
[ADR 0005](adr/0005-byok-provider-credentials.md).

## Status

All seven delivery slices are implemented. **Security review complete**
(`docs/security/byok-security-review.md`, signed off 2026-12-17) — the ADR's
host-compromise and log-leak limitations are real, not hypothetical.

## Enabling

```bash
BYOK_ENABLED=true
BYOK_MASTER_KEY=<a secret from your secret manager>   # never a compose file
```

Startup **fails** if `BYOK_ENABLED=true` and `BYOK_MASTER_KEY` is empty. There is
no silent downgrade: a deployment that cannot protect credentials does not
accept them. The KEK lives outside Postgres; the database stores only
AES-256-GCM ciphertext, a nonce, and `key_version`. Each row is bound to its
tenant, provider, and row id through GCM associated data, so a ciphertext copied
to another tenant cannot be decrypted.

Apply the migration (`alembic upgrade head`) before enabling the feature. The
`provider_credentials` table has real tenant RLS: a non-system session sees only
its own tenant's rows.

## Using it

Tenant self-service routes live under `/api/v1/user/provider-credentials` and
require a Supabase user-session Bearer token:

| Method   | Path                                       | Purpose                                   |
| -------- | ------------------------------------------ | ----------------------------------------- |
| `GET`    | `/api/v1/user/provider-credentials`        | List metadata (never the secret).         |
| `POST`   | `/api/v1/user/provider-credentials`        | Store a key for a provider + label.       |
| `DELETE` | `/api/v1/user/provider-credentials/{id}`   | Revoke a key.                             |

Responses contain `id`, `provider`, `label`, `key_suffix`, `fingerprint`,
`is_active`, and timestamps. Ciphertext and plaintext never leave the service
layer. The Settings UI shows the pasted key once locally and then discards it;
it never writes secrets to browser storage.

Provider names are normalized (`google-genai` → `gemini`, `anthropic` →
`claude`). A key may be supplied for any provider name; when the gateway routes
to a provider it cannot serve, the upstream error is surfaced to the caller as
usual. A credential is bound to its provider: it is never replayed against a
different fallback provider.

## Precedence and failure behavior

1. **Tenant credential first.** A request whose tenant has an active credential
   for the dispatched provider uses that credential for this call only. Adapters
   receive it as a per-call argument; the shared facade is never mutated.
2. **Platform env key only when no credential exists.** A missing credential is
   the sole condition for using `*_API_KEY` from the environment.
3. **Present but unusable fails closed.** Revoked credentials, deleted rows
   with no active replacement, and decryption failures return `403` with
   `error_code: byok_credential_unavailable`. The operator's key is never a
   substitute.
4. **Unsupported providers surface the upstream error.** The gateway does not
   invent a provider-specific error shape; whatever the upstream returns is
   normalized through the existing error envelopes.

`provider_credentials` are also reflected in `/v1/models`: a provider with no
platform key becomes available to a tenant that has an active BYOK credential
for it.

## Quota, metering, and breakers

- BYOK calls **skip platform quota** (`LlmQuotaGuard` and TPM `record_tokens`):
  they spend the tenant's provider account, not the operator's capacity.
- They are **still metered** in `llm_usage_logs`, tagged with
  `extra_metadata.billed = false` and `extra_metadata.upstream = "tenant"`.
- Circuit breakers are keyed by `(provider, credential_id)`, so a bad tenant key
  cannot open the breaker for tenants using platform keys.
- Audit events `byok.credential.created` / `.revoked` / `.used` carry metadata
  only. Credential-shaped payload keys are dropped by the event sanitizer, and
  upstream error bodies are redacted before being returned or logged.

## Cache hits

The cache key already includes `tenant_id`, so a BYOK tenant cannot receive
another tenant's response. Adding a credential fingerprint would fragment the
cache without improving correctness. A cache hit costs the tenant nothing
upstream — be aware that a cached answer produced no provider charge.

## Revocation and rotation

Revocation takes effect on the next request: secrets are decrypted per call,
with no in-process plaintext cache. To rotate a provider key, create a new
credential with a different label and revoke the old one.

### KEK rotation

`key_version` is stored on every row and each version's key is read from
`BYOK_MASTER_KEY_V{version}` (falling back to `BYOK_MASTER_KEY` for v1). To
rotate the KEK:

1. Keep the old KEK configured and add the new one (for example
   `BYOK_MASTER_KEY_V2`).
2. Call `POST /api/v1/admin/provider-credentials/kek/rewrap` with an admin key
   carrying the `byok:admin` scope and body `{"to_version": 2}`.
3. Inspect `rewrapped` / `skipped` in the response; rows already at the target
   version or undecryptable with any configured KEK are skipped, and the call is
   idempotent.
4. Once every row is at the target version and you have verified decryption,
   retire the old KEK.

Decryption tries the row's `key_version` and prior configured versions during
the rotation window. New encryptions currently use the compile-time
`KEY_VERSION` in `api/app/modules/provider_credentials/crypto.py`; bump it there
to make a new version the active write key. Per-credential DEKs and an HSM/KMS
abstraction remain the documented upgrade path.

## Limitations (read before rollout)

- **Host compromise is not mitigated.** Anyone able to read the process
  environment or secret manager can decrypt every stored credential. Envelope
  encryption protects the database (backups, snapshots, read-only SQL
  injection), not a compromised host.
- **Log/error leakage remains the highest-likelihood practical risk.** BYOK
  secrets are redacted from events and known upstream error paths, but every
  new log statement must avoid `extra={...}` fields containing credentials and
  must avoid putting secrets in URLs or exception strings.
- **Provider terms of service vary.** Some providers restrict resale,
  sub-account use, or key sharing across organizations. Confirm your
  arrangement with each provider before announcing BYOK to tenants.
- **A revoked key is only as immediate as the next request.** There is no push
  invalidation of in-flight calls.

# Deploying Echo Gate Web (`web/`) to Vercel

This guide covers deploying the Echo Gate Next.js frontend (`web/`) to **Vercel** first—with **Supabase Auth** enabled for SaaS sign-up, sign-in, password reset, and sign-out—and connecting it to your FastAPI gateway backend when ready.

---

## 1. Vercel Project Setup

1. Import the `echo-gate` repository in Vercel (**Add New → Project**).
2. Set **Root Directory** to `web`.
3. Leave **Framework Preset** as `Next.js` (also declared in `web/vercel.json`).
4. Note: `web/package.json` guards the monorepo `husky` `prepare` hook so `npm install` on Vercel skips git hook setup cleanly when `.git` is outside `web/`.
5. **Branch deployments are restricted by `git.deploymentEnabled` in
   `vercel.json`** (both `web/` and `api/` projects): only `staging`, `main`,
   and `master` trigger deployments — feature/fix/chore/dependabot branches
   and their PRs get no Preview deployment. The `"**": false` catch-all is
   required because minimatch `*` alone does not match branch names containing
   `/` (e.g. `feat/foo`); Vercel deploys when any matching rule is `true`, so
   the three allowlisted branches deploy despite also matching `**`.
   This controls *triggering* only — which branch is the Production
   deployment is still the project's Production Branch setting in the
   Vercel dashboard.

---

## 2. Environment Variables on Vercel

Configure these in **Project Settings → Environment Variables** (available to Production and Preview):

| Variable                               | Required             | Description                                                                                                                                                  |
| -------------------------------------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `NEXT_PUBLIC_SUPABASE_URL`             | Yes (for SaaS auth)  | Your Supabase project URL (`https://<ref>.supabase.co`).                                                                                                     |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | Yes (for SaaS auth)  | Your Supabase publishable / anon key.                                                                                                                        |
| `NEXT_PUBLIC_API_BASE_URL`             | When backend is live | HTTPS base URL of your Echo Gate FastAPI gateway (e.g. `https://echo-gate-api.onrender.com`). Defaults to `http://localhost:8000` if unset.                  |
| `NEXT_PUBLIC_APP_URL`                  | Optional             | Canonical origin if using a custom domain (otherwise `VERCEL_PROJECT_PRODUCTION_URL` / `VERCEL_URL` are used for metadata, `robots.txt`, and `sitemap.xml`). |
| `NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS` | Optional             | Comma-separated OAuth providers enabled in Supabase Auth (supports `github`, `google`).                                                                      |

> **Note on `NEXT_PUBLIC_*` variables:** Next.js inlines `NEXT_PUBLIC_*` environment variables at build time. Trigger a **Redeploy** on Vercel whenever you change `NEXT_PUBLIC_API_BASE_URL` or Supabase keys.

---

## 3. Supabase Auth URL Configuration

In your Supabase Dashboard (**Authentication → URL Configuration**):

1. **Site URL:** Set to your production Vercel URL, e.g. `https://your-app.vercel.app`.
2. **Redirect URLs:** Add:
   - `https://your-app.vercel.app/auth/callback`
   - `https://*-your-scope.vercel.app/auth/callback` (if using Vercel Preview deployments)
   - `http://localhost:3000/auth/callback` (for local development)

This enables:

- Email verification links (`/signup` → `/auth/callback` → `/settings`)
- Password recovery links (`/forgot-password` → `/auth/callback?next=/reset-password` → `/reset-password`)
- OAuth callbacks (when `NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS` is configured)

---

## 4. Connecting the FastAPI Gateway Backend

Once your Echo Gate backend is deployed (see [`llm-only-free-tier.md`](./llm-only-free-tier.md), the side-by-side Render/Railway guide [`render-railway.md`](./render-railway.md), or Docker/Helm guides):

1. Set **`NEXT_PUBLIC_API_BASE_URL`** in Vercel to your HTTPS gateway URL and redeploy `web/`.
2. Set **`CORS_ORIGINS`** on the Echo Gate backend to include your Vercel origin(s), e.g.:
   ```dotenv
   CORS_ORIGINS=https://your-app.vercel.app,http://localhost:3000
   ```
3. Enable Supabase JWT verification via JWKS and restrict anonymous providers on the backend so logged-in users unlock all configured providers while unauthenticated visitors only access free-tier providers (`groq`, `openrouter`):
   ```dotenv
   SUPABASE_AUTH_ENABLED=true
   SUPABASE_URL=https://<ref>.supabase.co
   # Optional override (auto-derived from SUPABASE_URL if unset):
   # SUPABASE_JWKS_URL=https://<ref>.supabase.co/auth/v1/.well-known/jwks.json
   SUPABASE_JWT_AUDIENCE=authenticated
   SUPABASE_JWT_ALGORITHMS=ES256,RS256
   ANONYMOUS_ALLOWED_PROVIDERS=groq,openrouter
   ```
   _(When `SUPABASE_AUTH_ENABLED=true` or `PYTHON_ENV=production`, `ANONYMOUS_ALLOWED_PROVIDERS` automatically defaults to `groq,openrouter` unless overridden.)_
4. Mount the `api_keys` / user surface on the gateway (`ENABLED_SURFACES=all`, or include `api_keys` alongside `health,models,chat,anthropic`).

---

## 5. Verification Checklist

1. **Frontend health check:** `GET https://your-app.vercel.app/api/health` returns `200` with `supabaseConfigured: true`.
2. **Landing & Auth routes:**
   - `/` renders the SaaS landing page with **Sign in** and **Sign up** navigation links.
   - `/signup` creates a Supabase user and handles email confirmation + resend.
   - `/login`, `/forgot-password`, `/reset-password`, and **Sign out** (both in the top navbar and workspace sidebar) work end-to-end.
3. **API Key provisioning:** Once the backend is connected, signing in and opening `/settings` loads `/api/v1/user/me` and lets the user create, rotate, and revoke `eg_...` keys.

---

## 6. Deploying the FastAPI Gateway to Vercel (optional)

Echo Gate's FastAPI gateway can also run on Vercel as a Python serverless function, which is convenient for end-to-end testing before moving to Render/Railway/Docker.

1. Create a **second Vercel project** importing the same repository.
2. Set **Root Directory** to `api`. The same branch restriction as §1 step 5
   applies via `git.deploymentEnabled` in `api/vercel.json` (only `staging`,
   `main`, and `master` deploy).
3. Vercel detects `api/vercel.json` and `api/requirements.txt` automatically.
4. Configure environment variables (same as Docker, see `.env.example`), at minimum:
   - `PYTHON_ENV=production`
   - `SUPABASE_AUTH_ENABLED=true` (if using Supabase auth)
   - `SUPABASE_URL` (or `SUPABASE_JWKS_URL`), `SUPABASE_JWT_AUDIENCE`, `SUPABASE_JWT_ALGORITHMS`
   - `DATABASE_URL` (Postgres with RLS role) and `REDIS_URL` (optional; degrades gracefully)
   - `INFERENCE_BASE_URL` (point at your inference-platform deployment)
   - `CORS_ORIGINS` including your web Vercel origin
5. Set `NEXT_PUBLIC_API_BASE_URL` on the **web** project to this API project's URL and redeploy `web/`.

Notes:

- Vercel serverless functions have execution-time limits; heavy workloads (embeddings/rerank) should stay on a dedicated host. This setup is intended for testing the full UI/API/Supabase flow.
- Celery background workers are not available on Vercel; cache warming/shadow tasks run only where a worker is deployed.

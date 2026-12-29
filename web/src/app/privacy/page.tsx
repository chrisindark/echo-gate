import { CookiePreferencesButton } from '@/components/cookie-consent-banner';
import { publicEnv } from '@/lib/env';
import { Cookie, ShieldCheck } from 'lucide-react';
import type { Metadata } from 'next';
import Link from 'next/link';
import React from 'react';

export const metadata: Metadata = {
  title: 'Privacy & Cookie Policy',
  description:
    'How Echo Gate handles cookies, browser storage, analytics, prompts, cache data, and privacy rights.',
};

const LAST_UPDATED = 'December 28, 2026';

export default function PrivacyPolicyPage() {
  const contactEmail = publicEnv.NEXT_PUBLIC_PRIVACY_EMAIL?.trim() || '';

  return (
    <div className="flex-1 bg-background">
      <div className="mx-auto max-w-4xl px-4 py-10 sm:px-6 sm:py-14 space-y-10">
        <header className="space-y-3 border-b border-border/70 pb-6">
          <div className="inline-flex items-center gap-2 rounded-full border border-primary/20 bg-primary/10 px-3 py-1 text-xs font-medium text-primary">
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Privacy &amp; Cookies</span>
          </div>
          <h1 className="text-3xl font-bold tracking-tight text-foreground sm:text-4xl">
            Privacy &amp; Cookie Policy
          </h1>
          <p className="text-sm text-muted-foreground">
            Last updated: {LAST_UPDATED}. This notice explains what Echo Gate
            stores in your browser, what the gateway backend processes, and how
            you can control your preferences.
          </p>
        </header>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold text-foreground">
            1. Cookies &amp; Browser Storage
          </h2>
          <p className="text-sm leading-relaxed text-muted-foreground">
            The Echo Gate gateway API sets{' '}
            <strong className="text-foreground">no HTTP cookies</strong>. API
            requests authenticate with{' '}
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
              X-API-Key
            </code>{' '}
            or{' '}
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
              Authorization: Bearer
            </code>{' '}
            headers. The web console uses only the following cookies and local
            browser storage:
          </p>

          <div className="overflow-x-auto rounded-xl border border-border bg-card">
            <table className="w-full text-left text-xs sm:text-sm">
              <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                <tr>
                  <th className="px-4 py-3 font-semibold">Name / Mechanism</th>
                  <th className="px-4 py-3 font-semibold">Category</th>
                  <th className="px-4 py-3 font-semibold">Purpose</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70 text-muted-foreground">
                <tr>
                  <td className="px-4 py-3 font-mono text-xs text-foreground">
                    sb-&lt;project-ref&gt;-auth-token
                    <span className="block font-sans text-xs text-muted-foreground">
                      plus chunked <code className="font-mono">.0</code>,{' '}
                      <code className="font-mono">.1</code> and PKCE{' '}
                      <code className="font-mono">*-code-verifier</code> cookies
                    </span>
                  </td>
                  <td className="px-4 py-3 text-foreground">
                    Strictly necessary (HTTP cookies)
                  </td>
                  <td className="px-4 py-3">
                    Keeps your session signed in and completes OAuth / password
                    recovery flows when Supabase Auth is enabled.
                  </td>
                </tr>
                <tr>
                  <td className="px-4 py-3 font-mono text-xs text-foreground">
                    echo_gate_theme
                  </td>
                  <td className="px-4 py-3 text-foreground">
                    Strictly necessary (localStorage)
                  </td>
                  <td className="px-4 py-3">
                    Remembers your light or dark appearance preference.
                  </td>
                </tr>
                <tr>
                  <td className="px-4 py-3 font-mono text-xs text-foreground">
                    echo_gate_sidebar_collapsed
                  </td>
                  <td className="px-4 py-3 text-foreground">
                    Strictly necessary (localStorage)
                  </td>
                  <td className="px-4 py-3">
                    Remembers whether the console sidebar is expanded or
                    collapsed.
                  </td>
                </tr>
                <tr>
                  <td className="px-4 py-3 font-mono text-xs text-foreground">
                    echo_gate_api_key, echo_gate_admin_key,
                    echo_gate_quota_tenant, echo_gate_tenant_id
                  </td>
                  <td className="px-4 py-3 text-foreground">
                    Strictly necessary (localStorage)
                  </td>
                  <td className="px-4 py-3">
                    Stores credentials and default quota tenant you enter on the
                    Settings page so requests work across reloads (the legacy{' '}
                    <code className="font-mono text-xs">
                      echo_gate_tenant_id
                    </code>{' '}
                    key is only read as a fallback). Clearable anytime in{' '}
                    <Link
                      href="/settings"
                      className="text-primary hover:underline"
                    >
                      Settings
                    </Link>
                    .
                  </td>
                </tr>
                <tr>
                  <td className="px-4 py-3 font-mono text-xs text-foreground">
                    echo_gate_playground_handoff
                  </td>
                  <td className="px-4 py-3 text-foreground">
                    Strictly necessary (sessionStorage)
                  </td>
                  <td className="px-4 py-3">
                    Temporarily carries a prompt from Playground to
                    Conversations and is cleared immediately after reading.
                  </td>
                </tr>
                <tr>
                  <td className="px-4 py-3 font-mono text-xs text-foreground">
                    echo_gate_cookie_consent
                  </td>
                  <td className="px-4 py-3 text-foreground">
                    Strictly necessary (localStorage)
                  </td>
                  <td className="px-4 py-3">
                    Saves your choice (
                    <code className="font-mono">essential</code> or{' '}
                    <code className="font-mono">all</code>) for optional
                    analytics.
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold text-foreground">
            2. Optional Analytics (Opt-In Only)
          </h2>
          <p className="text-sm leading-relaxed text-muted-foreground">
            If you choose{' '}
            <strong className="text-foreground">Accept analytics</strong>, the
            web app loads{' '}
            <strong className="text-foreground">Vercel Web Analytics</strong>{' '}
            and{' '}
            <strong className="text-foreground">Vercel Speed Insights</strong>{' '}
            to understand aggregate traffic and page performance. Both are
            designed by Vercel to operate without advertising or cross-site
            tracking cookies. If you select{' '}
            <strong className="text-foreground">Essential only</strong>, neither
            script is loaded; if you had previously accepted analytics, both
            scripts are removed from the page and event sending is disabled
            immediately.
          </p>
          <div className="pt-1">
            <CookiePreferencesButton className="inline-flex items-center gap-2 rounded-lg border border-border bg-card px-3.5 py-2 text-xs font-medium text-foreground transition-colors hover:bg-muted">
              <Cookie className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
              <span>Update Cookie Preferences</span>
            </CookiePreferencesButton>
          </div>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold text-foreground">
            3. Gateway Backend Data Processing
          </h2>
          <ul className="list-disc space-y-2 pl-5 text-sm leading-relaxed text-muted-foreground">
            <li>
              <strong className="text-foreground">
                Prompts, completions &amp; conversations:
              </strong>{' '}
              Stored in PostgreSQL (tenant- and user-isolated with Row-Level
              Security) so multi-turn conversations, traces, and usage analytics
              work.
            </li>
            <li>
              <strong className="text-foreground">
                Semantic &amp; exact cache:
              </strong>{' '}
              Responses may be cached in Redis and the configured vector store
              (Qdrant or pgvector) to reduce latency and token spend. Entries
              are scoped per tenant and respect TTL/retention policies.
            </li>
            <li>
              <strong className="text-foreground">
                Zero-retention &amp; PII redaction:
              </strong>{' '}
              Requests sent with{' '}
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
                disable_log: true
              </code>{' '}
              bypass cache reads/writes and skip conversation/log persistence.
              Optional{' '}
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
                redact_pii: true
              </code>{' '}
              scrubs supported PII before forwarding and persisting.
            </li>
            <li>
              <strong className="text-foreground">
                Rate-limiting identifiers:
              </strong>{' '}
              For anonymous callers, the gateway hashes the client IP address
              (plus an optional{' '}
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
                X-Session-ID
              </code>
              ) server-side solely for rate limiting and thread ownership.
            </li>
            <li>
              <strong className="text-foreground">Service logs:</strong>{' '}
              Standard access logs record the client IP address and request path
              for security, abuse prevention, and troubleshooting.
            </li>
            <li>
              <strong className="text-foreground">
                Upstream LLM providers:
              </strong>{' '}
              On cache misses (or when bypassing the cache), prompts are
              forwarded to the provider you select (for example OpenAI,
              Anthropic, Google Gemini, Groq, OpenRouter, or self-hosted Ollama)
              under that provider&apos;s privacy policy.
            </li>
            <li>
              <strong className="text-foreground">
                Accounts &amp; API keys:
              </strong>{' '}
              Plaintext API keys are shown once; only SHA-256 hashes are stored.
              BYOK provider credentials are stored encrypted at rest.
            </li>
          </ul>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold text-foreground">
            4. Third-Party Processors
          </h2>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Depending on deployment configuration, data may be processed by
            infrastructure and model providers including{' '}
            <strong className="text-foreground">Supabase</strong> (optional
            authentication), <strong className="text-foreground">Vercel</strong>{' '}
            (frontend hosting and opt-in analytics/performance telemetry), and
            the LLM providers enabled by your operator.
          </p>
        </section>

        <section className="space-y-3">
          <h2 className="text-xl font-semibold text-foreground">
            5. Your Rights &amp; Data Deletion
          </h2>
          <p className="text-sm leading-relaxed text-muted-foreground">
            Depending on your jurisdiction (including GDPR, UK GDPR, CCPA/CPRA,
            India&apos;s DPDP Act, and Brazil&apos;s LGPD), you may have rights
            to access, export, correct, or erase your personal data, and to
            withdraw consent for optional analytics at any time.
          </p>
          <ul className="list-disc space-y-1.5 pl-5 text-sm leading-relaxed text-muted-foreground">
            <li>
              You can delete individual conversations directly in{' '}
              <Link
                href="/conversations"
                className="text-primary hover:underline"
              >
                Conversations
              </Link>{' '}
              and clear saved browser credentials in{' '}
              <Link href="/settings" className="text-primary hover:underline">
                Settings
              </Link>
              .
            </li>
            <li>
              Operators can export or erase tenant data using the gateway&apos;s
              admin retention endpoints (
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
                /api/v1/admin/tenants/{'{tenant_id}'}/export
              </code>{' '}
              and{' '}
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
                /erase
              </code>
              ).
            </li>
            <li>
              For privacy inquiries or data subject requests, contact{' '}
              {contactEmail ? (
                <a
                  href={`mailto:${contactEmail}`}
                  className="font-medium text-primary hover:underline"
                >
                  {contactEmail}
                </a>
              ) : (
                <span className="text-foreground">
                  your deployment administrator (configure{' '}
                  <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs">
                    NEXT_PUBLIC_PRIVACY_EMAIL
                  </code>{' '}
                  to display a contact address here)
                </span>
              )}
              .
            </li>
          </ul>
        </section>

        <footer className="border-t border-border/70 pt-6 flex flex-wrap items-center justify-between gap-3 text-xs text-muted-foreground">
          <Link href="/" className="hover:text-foreground transition-colors">
            ← Back to Echo Gate
          </Link>
          <CookiePreferencesButton className="hover:text-foreground transition-colors">
            Cookie Preferences
          </CookiePreferencesButton>
        </footer>
      </div>
    </div>
  );
}

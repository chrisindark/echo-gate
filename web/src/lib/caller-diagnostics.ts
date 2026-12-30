// Caller-scoped quota and routing diagnostics helpers.
//
// The gateway exposes caller quota in the standard X-RateLimit-* headers,
// preflight snapshots via GET /api/v1/chat/quota, and routing attempt details in
// X-EchoGate-Route-Attempts. Provider fleet capacity is intentionally not
// represented here: upstream signals are labelled as observed/transient.

import { API_ROOT, errorMessageFrom } from '@/lib/api';
import { buildAuthHeaders } from '@/lib/providers';

export interface QuotaWindow {
  limit: number;
  used: number;
  remaining: number;
  reset_seconds: number;
}

export interface CallerQuota {
  scope: 'api_key' | 'anonymous' | 'caller';
  provider?: string | null;
  model?: string | null;
  uses_defaults?: boolean;
  available: boolean;
  rpm: QuotaWindow;
  tpm: QuotaWindow;
}

export interface RoutingAttempt {
  service: string;
  model: string;
  outcome: 'success' | 'skipped' | 'error' | string;
  reason: string;
  status_code?: number;
  upstream_retry_after_seconds?: number;
  upstream_limit_observed?: boolean;
}

export interface RoutingDiagnostics {
  requested_provider?: string | null;
  requested_model?: string | null;
  attempts: RoutingAttempt[];
  truncated?: boolean;
}

function parseIntHeader(headers: Headers, name: string): number | null {
  const raw = headers.get(name);
  if (raw === null) return null;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) ? parsed : null;
}

export function applyQuotaHeaders(
  previous: CallerQuota | null,
  headers: Headers
): CallerQuota | null {
  const limitRequests = parseIntHeader(headers, 'x-ratelimit-limit-requests');
  const remainingRequests = parseIntHeader(
    headers,
    'x-ratelimit-remaining-requests'
  );
  const resetRequests = parseIntHeader(headers, 'x-ratelimit-reset-requests');
  const limitTokens = parseIntHeader(headers, 'x-ratelimit-limit-tokens');
  const remainingTokens = parseIntHeader(
    headers,
    'x-ratelimit-remaining-tokens'
  );
  const resetTokens = parseIntHeader(headers, 'x-ratelimit-reset-tokens');

  if (
    limitRequests === null ||
    remainingRequests === null ||
    resetRequests === null ||
    limitTokens === null ||
    remainingTokens === null ||
    resetTokens === null
  ) {
    return previous;
  }

  const base: CallerQuota =
    previous ??
    ({
      scope: 'caller',
      uses_defaults: false,
      available: true,
      rpm: {
        limit: limitRequests,
        used: Math.max(0, limitRequests - remainingRequests),
        remaining: remainingRequests,
        reset_seconds: resetRequests,
      },
      tpm: {
        limit: limitTokens,
        used: Math.max(0, limitTokens - remainingTokens),
        remaining: remainingTokens,
        reset_seconds: resetTokens,
      },
    } satisfies CallerQuota);

  return {
    ...base,
    available: true,
    rpm: {
      limit: limitRequests,
      used: Math.max(0, limitRequests - remainingRequests),
      remaining: remainingRequests,
      reset_seconds: resetRequests,
    },
    tpm: {
      limit: limitTokens,
      used: Math.max(0, limitTokens - remainingTokens),
      remaining: remainingTokens,
      reset_seconds: resetTokens,
    },
  };
}

export function parseRoutingHeaders(
  headers: Headers
): RoutingDiagnostics | null {
  const raw = headers.get('x-echogate-route-attempts');
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as RoutingDiagnostics;
    if (!parsed || !Array.isArray(parsed.attempts)) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function parseRoutingFromErrorPayload(
  payload: unknown
): RoutingDiagnostics | null {
  if (!payload || typeof payload !== 'object') return null;
  const error = (payload as Record<string, unknown>).error;
  if (!error || typeof error !== 'object') return null;
  const attempts = (error as Record<string, unknown>).route_attempts;
  if (!attempts || typeof attempts !== 'object') return null;
  const diag = attempts as RoutingDiagnostics;
  return Array.isArray(diag.attempts) ? diag : null;
}

export async function fetchCallerQuota(options: {
  apiKey?: string | null;
  accessToken?: string | null;
  organizationId?: number | string | null;
  provider?: string | null;
  model?: string | null;
  signal?: AbortSignal;
}): Promise<CallerQuota | null> {
  const params = new URLSearchParams();
  if (options.provider) params.set('provider', options.provider);
  if (options.model) params.set('model', options.model);
  const query = params.toString();
  const res = await fetch(`${API_ROOT}/api/v1/chat/quota${query ? `?${query}` : ''}`, {
    headers: buildAuthHeaders(
      options.apiKey,
      options.accessToken,
      options.organizationId
    ),
    signal: options.signal,
  });
  if (!res.ok) return null;
  return (await res.json()) as CallerQuota;
}

export function describeQuotaReason(reason: string): string {
  switch (reason) {
    case 'rpm':
      return 'caller RPM limit';
    case 'tpm':
      return 'caller TPM limit';
    case 'budget':
      return 'caller budget exhausted';
    default:
      return reason.replace(/_/g, ' ');
  }
}

export function describeRoutingReason(attempt: RoutingAttempt): string {
  if (attempt.outcome === 'success' && attempt.reason === 'ok') return 'served';
  if (attempt.outcome === 'skipped') {
    switch (attempt.reason) {
      case 'circuit_open':
        return 'skipped — provider temporarily degraded';
      case 'bulkhead_saturated':
        return 'skipped — gateway concurrency limit';
      case 'timeout_budget':
        return 'skipped — request timeout budget exhausted';
      default:
        return `skipped — ${attempt.reason.replace(/_/g, ' ')}`;
    }
  }
  switch (attempt.reason) {
    case 'provider_rate_limit':
      return 'upstream rate limit observed';
    case 'provider_quota_exceeded':
      return 'upstream quota exhausted';
    case 'provider_unavailable':
      return 'upstream unavailable';
    case 'provider_timeout':
      return 'upstream timeout';
    case 'provider_auth_error':
      return 'upstream authentication error';
    case 'provider_invalid_request':
      return 'upstream rejected request';
    case 'provider_error':
      return 'upstream error';
    default:
      return attempt.reason.replace(/_/g, ' ');
  }
}

export function describeAttempt(attempt: RoutingAttempt): string {
  const parts = [describeRoutingReason(attempt)];
  if (typeof attempt.status_code === 'number') {
    parts.push(`HTTP ${attempt.status_code}`);
  }
  if (typeof attempt.upstream_retry_after_seconds === 'number') {
    parts.push(`retry ~${attempt.upstream_retry_after_seconds}s`);
  } else if (attempt.upstream_limit_observed) {
    parts.push('upstream limit signal observed');
  }
  return parts.join(' · ');
}

export function enrichErrorWithDiagnostics(
  message: string,
  status: number,
  headers: Headers
): string {
  const reason = headers.get('x-echogate-quota-reason');
  if (reason) {
    const limitRequests = parseIntHeader(headers, 'x-ratelimit-limit-requests');
    const remainingRequests = parseIntHeader(
      headers,
      'x-ratelimit-remaining-requests'
    );
    const resetRequests = parseIntHeader(headers, 'x-ratelimit-reset-requests');
    const limitTokens = parseIntHeader(headers, 'x-ratelimit-limit-tokens');
    const remainingTokens = parseIntHeader(
      headers,
      'x-ratelimit-remaining-tokens'
    );
    const resetTokens = parseIntHeader(headers, 'x-ratelimit-reset-tokens');
    if (reason === 'rpm' && limitRequests !== null) {
      return `${message} (caller RPM ${remainingRequests ?? 0}/${limitRequests}${
        resetRequests !== null ? `, resets in ${resetRequests}s` : ''
      })`;
    }
    if (reason === 'tpm' && limitTokens !== null) {
      return `${message} (caller TPM ${remainingTokens ?? 0}/${limitTokens}${
        resetTokens !== null ? `, resets in ${resetTokens}s` : ''
      })`;
    }
    if (reason === 'budget') {
      return `${message} (caller budget exhausted)`;
    }
  }

  if (status >= 400) {
    const routing = parseRoutingHeaders(headers);
    const failed = routing?.attempts
      ?.slice()
      .reverse()
      .find((attempt) => attempt.outcome !== 'success');
    if (failed) {
      return `${message} (${failed.service}/${failed.model}: ${describeAttempt(
        failed
      )})`;
    }
  }
  return message;
}

export function errorBodyMessage(body: unknown, fallback: string): string {
  return errorMessageFrom(body, fallback);
}

export function formatQuotaCount(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return `${value}`;
}

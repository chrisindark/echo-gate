import { describe, expect, it } from 'vitest';
import {
  applyQuotaHeaders,
  describeAttempt,
  describeQuotaReason,
  describeRoutingReason,
  enrichErrorWithDiagnostics,
  formatQuotaCount,
  parseRoutingFromErrorPayload,
  parseRoutingHeaders,
  type CallerQuota,
  type RoutingAttempt,
} from './caller-diagnostics';

function quotaHeaders(values: {
  limitRequests?: string;
  remainingRequests?: string;
  resetRequests?: string;
  limitTokens?: string;
  remainingTokens?: string;
  resetTokens?: string;
}): Headers {
  const headers = new Headers();
  if (values.limitRequests !== undefined) {
    headers.set('x-ratelimit-limit-requests', values.limitRequests);
  }
  if (values.remainingRequests !== undefined) {
    headers.set('x-ratelimit-remaining-requests', values.remainingRequests);
  }
  if (values.resetRequests !== undefined) {
    headers.set('x-ratelimit-reset-requests', values.resetRequests);
  }
  if (values.limitTokens !== undefined) {
    headers.set('x-ratelimit-limit-tokens', values.limitTokens);
  }
  if (values.remainingTokens !== undefined) {
    headers.set('x-ratelimit-remaining-tokens', values.remainingTokens);
  }
  if (values.resetTokens !== undefined) {
    headers.set('x-ratelimit-reset-tokens', values.resetTokens);
  }
  return headers;
}

const fullQuotaHeaders = {
  limitRequests: '60',
  remainingRequests: '42',
  resetRequests: '12',
  limitTokens: '100000',
  remainingTokens: '90000',
  resetTokens: '30',
};

describe('applyQuotaHeaders', () => {
  it('returns null when previous is null and any of the six headers is missing', () => {
    const headers = quotaHeaders({
      ...fullQuotaHeaders,
      resetTokens: undefined,
    });
    expect(applyQuotaHeaders(null, headers)).toBeNull();
    expect(applyQuotaHeaders(null, new Headers())).toBeNull();
  });

  it('returns the previous value unchanged when header values are non-numeric', () => {
    const previous: CallerQuota = {
      scope: 'api_key',
      provider: 'groq',
      model: 'llama',
      available: false,
      rpm: { limit: 1, used: 0, remaining: 1, reset_seconds: 1 },
      tpm: { limit: 2, used: 0, remaining: 2, reset_seconds: 2 },
    };
    const headers = quotaHeaders({
      ...fullQuotaHeaders,
      limitRequests: 'not-a-number',
    });
    expect(applyQuotaHeaders(previous, headers)).toBe(previous);
    expect(applyQuotaHeaders(null, headers)).toBeNull();
  });

  it('builds a caller quota from all six headers when previous is null', () => {
    const quota = applyQuotaHeaders(null, quotaHeaders(fullQuotaHeaders));
    expect(quota).toEqual({
      scope: 'caller',
      available: true,
      uses_defaults: false,
      rpm: { limit: 60, used: 18, remaining: 42, reset_seconds: 12 },
      tpm: { limit: 100000, used: 10000, remaining: 90000, reset_seconds: 30 },
    });
  });

  it('preserves other previous fields while overwriting rpm/tpm and setting available', () => {
    const previous: CallerQuota = {
      scope: 'api_key',
      provider: 'openai',
      model: 'gpt-4o',
      uses_defaults: true,
      available: false,
      rpm: { limit: 1, used: 1, remaining: 0, reset_seconds: 99 },
      tpm: { limit: 1, used: 1, remaining: 0, reset_seconds: 99 },
    };
    const quota = applyQuotaHeaders(previous, quotaHeaders(fullQuotaHeaders));
    expect(quota).toEqual({
      scope: 'api_key',
      provider: 'openai',
      model: 'gpt-4o',
      uses_defaults: true,
      available: true,
      rpm: { limit: 60, used: 18, remaining: 42, reset_seconds: 12 },
      tpm: { limit: 100000, used: 10000, remaining: 90000, reset_seconds: 30 },
    });
  });

  it('clamps used to 0 when remaining exceeds limit', () => {
    const quota = applyQuotaHeaders(
      null,
      quotaHeaders({
        limitRequests: '10',
        remainingRequests: '25',
        resetRequests: '5',
        limitTokens: '100',
        remainingTokens: '150',
        resetTokens: '7',
      })
    );
    expect(quota?.rpm.used).toBe(0);
    expect(quota?.tpm.used).toBe(0);
    expect(quota?.rpm.remaining).toBe(25);
    expect(quota?.tpm.remaining).toBe(150);
  });

  it('returns the previous object when headers are absent', () => {
    const previous: CallerQuota = {
      scope: 'caller',
      available: true,
      rpm: { limit: 60, used: 18, remaining: 42, reset_seconds: 12 },
      tpm: { limit: 100000, used: 10000, remaining: 90000, reset_seconds: 30 },
    };
    expect(applyQuotaHeaders(previous, new Headers())).toBe(previous);
  });
});

describe('parseRoutingHeaders', () => {
  it('returns null when the header is absent', () => {
    expect(parseRoutingHeaders(new Headers())).toBeNull();
  });

  it('returns null for invalid JSON', () => {
    const headers = new Headers({ 'x-echogate-route-attempts': '{bad json' });
    expect(parseRoutingHeaders(headers)).toBeNull();
  });

  it('returns null when attempts is missing or not an array', () => {
    const missing = new Headers({
      'x-echogate-route-attempts': JSON.stringify({ requested_model: 'x' }),
    });
    const notArray = new Headers({
      'x-echogate-route-attempts': JSON.stringify({ attempts: 'nope' }),
    });
    expect(parseRoutingHeaders(missing)).toBeNull();
    expect(parseRoutingHeaders(notArray)).toBeNull();
  });

  it('returns the parsed object when attempts is an array', () => {
    const payload = {
      requested_provider: 'groq',
      requested_model: 'llama',
      attempts: [
        {
          service: 'groq',
          model: 'llama',
          outcome: 'success',
          reason: 'ok',
        },
      ],
      truncated: false,
    };
    const headers = new Headers({
      'x-echogate-route-attempts': JSON.stringify(payload),
    });
    expect(parseRoutingHeaders(headers)).toEqual(payload);
  });
});

describe('parseRoutingFromErrorPayload', () => {
  it('returns null for null, undefined, and non-object payloads', () => {
    expect(parseRoutingFromErrorPayload(null)).toBeNull();
    expect(parseRoutingFromErrorPayload(undefined)).toBeNull();
    expect(parseRoutingFromErrorPayload('oops')).toBeNull();
    expect(parseRoutingFromErrorPayload(42)).toBeNull();
  });

  it('returns null when error is missing or not an object', () => {
    expect(parseRoutingFromErrorPayload({})).toBeNull();
    expect(parseRoutingFromErrorPayload({ error: 'bad' })).toBeNull();
    expect(parseRoutingFromErrorPayload({ error: null })).toBeNull();
  });

  it('returns null when route_attempts is missing or not an object', () => {
    expect(parseRoutingFromErrorPayload({ error: {} })).toBeNull();
    expect(
      parseRoutingFromErrorPayload({ error: { route_attempts: 'nope' } })
    ).toBeNull();
  });

  it('returns null when attempts is not an array', () => {
    expect(
      parseRoutingFromErrorPayload({
        error: { route_attempts: { attempts: 'nope' } },
      })
    ).toBeNull();
    expect(
      parseRoutingFromErrorPayload({
        error: { route_attempts: {} },
      })
    ).toBeNull();
  });

  it('returns the diagnostics object when attempts is an array', () => {
    const diagnostics = {
      requested_provider: 'openai',
      requested_model: 'gpt-4o',
      attempts: [
        {
          service: 'openai',
          model: 'gpt-4o',
          outcome: 'error',
          reason: 'provider_timeout',
        },
      ],
    };
    expect(
      parseRoutingFromErrorPayload({
        error: { route_attempts: diagnostics },
      })
    ).toEqual(diagnostics);
  });
});

describe('describeQuotaReason', () => {
  it('maps known reasons', () => {
    expect(describeQuotaReason('rpm')).toBe('caller RPM limit');
    expect(describeQuotaReason('tpm')).toBe('caller TPM limit');
    expect(describeQuotaReason('budget')).toBe('caller budget exhausted');
  });

  it('replaces underscores with spaces for unknown reasons', () => {
    expect(describeQuotaReason('custom_quota_reason')).toBe(
      'custom quota reason'
    );
  });
});

function attempt(overrides: Partial<RoutingAttempt>): RoutingAttempt {
  return {
    service: 'groq',
    model: 'llama',
    outcome: 'error',
    reason: 'provider_error',
    ...overrides,
  };
}

describe('describeRoutingReason', () => {
  it('describes success/ok as served', () => {
    expect(
      describeRoutingReason(attempt({ outcome: 'success', reason: 'ok' }))
    ).toBe('served');
  });

  it('maps known skipped reasons to em-dash messages', () => {
    expect(
      describeRoutingReason(
        attempt({ outcome: 'skipped', reason: 'circuit_open' })
      )
    ).toBe('skipped — provider temporarily degraded');
    expect(
      describeRoutingReason(
        attempt({ outcome: 'skipped', reason: 'bulkhead_saturated' })
      )
    ).toBe('skipped — gateway concurrency limit');
    expect(
      describeRoutingReason(
        attempt({ outcome: 'skipped', reason: 'timeout_budget' })
      )
    ).toBe('skipped — request timeout budget exhausted');
  });

  it('formats unknown skipped reasons with underscores as spaces', () => {
    expect(
      describeRoutingReason(
        attempt({ outcome: 'skipped', reason: 'some_custom_reason' })
      )
    ).toBe('skipped — some custom reason');
  });

  it('maps known error reasons', () => {
    const cases: Array<[string, string]> = [
      ['provider_rate_limit', 'upstream rate limit observed'],
      ['provider_quota_exceeded', 'upstream quota exhausted'],
      ['provider_unavailable', 'upstream unavailable'],
      ['provider_timeout', 'upstream timeout'],
      ['provider_auth_error', 'upstream authentication error'],
      ['provider_invalid_request', 'upstream rejected request'],
      ['provider_error', 'upstream error'],
    ];
    for (const [reason, expected] of cases) {
      expect(describeRoutingReason(attempt({ reason }))).toBe(expected);
    }
  });

  it('replaces underscores with spaces for unknown reasons', () => {
    expect(describeRoutingReason(attempt({ reason: 'other_failure' }))).toBe(
      'other failure'
    );
  });
});

describe('describeAttempt', () => {
  it('returns only the reason', () => {
    expect(
      describeAttempt(
        attempt({ outcome: 'success', reason: 'ok' })
      )
    ).toBe('served');
  });

  it('joins the reason with HTTP status when status_code is a number', () => {
    expect(
      describeAttempt(
        attempt({ reason: 'provider_timeout', status_code: 504 })
      )
    ).toBe('upstream timeout · HTTP 504');
  });

  it('appends retry suffix, taking precedence over limit-observed', () => {
    expect(
      describeAttempt(
        attempt({
          reason: 'provider_rate_limit',
          status_code: 429,
          upstream_retry_after_seconds: 7,
          upstream_limit_observed: true,
        })
      )
    ).toBe('upstream rate limit observed · HTTP 429 · retry ~7s');
  });

  it('appends limit-observed suffix when there is no retry value', () => {
    expect(
      describeAttempt(
        attempt({
          reason: 'provider_rate_limit',
          upstream_limit_observed: true,
        })
      )
    ).toBe('upstream rate limit observed · upstream limit signal observed');
  });
});

describe('enrichErrorWithDiagnostics', () => {
  it('appends the RPM clause including reset seconds', () => {
    const headers = quotaHeaders({
      limitRequests: '60',
      remainingRequests: '12',
      resetRequests: '9',
      limitTokens: '100000',
      remainingTokens: '500',
      resetTokens: '30',
    });
    headers.set('x-echogate-quota-reason', 'rpm');
    expect(enrichErrorWithDiagnostics('Too many requests', 429, headers)).toBe(
      'Too many requests (caller RPM 12/60, resets in 9s)'
    );
  });

  it('omits reset clause and defaults remaining to 0 when missing', () => {
    const headers = quotaHeaders({ limitRequests: '60' });
    headers.set('x-echogate-quota-reason', 'rpm');
    expect(enrichErrorWithDiagnostics('Too many requests', 429, headers)).toBe(
      'Too many requests (caller RPM 0/60)'
    );
  });

  it('appends the TPM clause including reset seconds', () => {
    const headers = quotaHeaders({
      limitTokens: '100000',
      remainingTokens: '250',
      resetTokens: '15',
    });
    headers.set('x-echogate-quota-reason', 'tpm');
    expect(enrichErrorWithDiagnostics('Too many tokens', 429, headers)).toBe(
      'Too many tokens (caller TPM 250/100000, resets in 15s)'
    );
  });

  it('omits reset clause and defaults remaining to 0 for TPM when missing', () => {
    const headers = quotaHeaders({ limitTokens: '100000' });
    headers.set('x-echogate-quota-reason', 'tpm');
    expect(enrichErrorWithDiagnostics('Too many tokens', 429, headers)).toBe(
      'Too many tokens (caller TPM 0/100000)'
    );
  });

  it('appends budget exhausted clause', () => {
    const headers = new Headers({
      'x-echogate-quota-reason': 'budget',
    });
    expect(enrichErrorWithDiagnostics('No budget', 402, headers)).toBe(
      'No budget (caller budget exhausted)'
    );
  });

  it('appends the last non-success routing attempt for status >= 400', () => {
    const headers = new Headers({
      'x-echogate-route-attempts': JSON.stringify({
        attempts: [
          {
            service: 'openai',
            model: 'gpt-4o',
            outcome: 'error',
            reason: 'provider_rate_limit',
            status_code: 429,
          },
          {
            service: 'groq',
            model: 'llama',
            outcome: 'error',
            reason: 'provider_timeout',
            status_code: 504,
          },
          {
            service: 'groq',
            model: 'llama-2',
            outcome: 'success',
            reason: 'ok',
          },
        ],
      }),
    });
    expect(enrichErrorWithDiagnostics('All failed', 502, headers)).toBe(
      'All failed (groq/llama: upstream timeout · HTTP 504)'
    );
  });

  it('returns the original message when neither quota nor routing applies', () => {
    expect(enrichErrorWithDiagnostics('Boom', 500, new Headers())).toBe('Boom');
    const routingOnly = new Headers({
      'x-echogate-route-attempts': JSON.stringify({
        attempts: [
          {
            service: 'groq',
            model: 'llama',
            outcome: 'error',
            reason: 'provider_error',
            status_code: 500,
          },
        ],
      }),
    });
    expect(enrichErrorWithDiagnostics('Boom', 200, routingOnly)).toBe('Boom');
  });
});

describe('formatQuotaCount', () => {
  it('renders values below 1000 verbatim', () => {
    expect(formatQuotaCount(0)).toBe('0');
    expect(formatQuotaCount(999)).toBe('999');
  });

  it('renders thousands with one decimal and a k suffix', () => {
    expect(formatQuotaCount(1000)).toBe('1.0k');
    expect(formatQuotaCount(1500)).toBe('1.5k');
  });

  it('renders millions with one decimal and an M suffix', () => {
    expect(formatQuotaCount(1_000_000)).toBe('1.0M');
    expect(formatQuotaCount(2_500_000)).toBe('2.5M');
  });
});

import type { ErrorEvent } from '@sentry/nextjs';

const SENSITIVE_HEADER_RE =
  /^(authorization|cookie|set-cookie|x-api-key|x-admin-key)$/i;
const SENSITIVE_KEY_RE =
  /(authorization|cookie|password|passwd|secret|token|api[_-]?key|signature|credential)/i;
const SENSITIVE_TEXT_PATTERNS: ReadonlyArray<[RegExp, string]> = [
  [/\bBearer\s+[A-Za-z0-9\-._~+/]+=*/gi, 'Bearer [REDACTED]'],
  [
    /([?&](?:token|access_token|refresh_token|api_key|apikey|secret|password|passwd)=)[^&\s]+/gi,
    '$1[REDACTED]',
  ],
  [
    /((?:postgres(?:ql)?|redis|rediss):\/\/[^:\s/]+:)[^@\s/]+(@)/gi,
    '$1[REDACTED]$2',
  ],
];

export function redactSentryText(text: string): string {
  let out = text;
  for (const [pattern, replacement] of SENSITIVE_TEXT_PATTERNS) {
    out = out.replace(pattern, replacement);
  }
  return out;
}

export function scrubRecord(value: unknown, depth = 0): unknown {
  if (value === null || value === undefined) return value;
  if (typeof value === 'string') return redactSentryText(value);
  if (typeof value !== 'object') return value;
  if (depth >= 8) return '[Truncated]';
  if (Array.isArray(value)) {
    return value.map((item) => scrubRecord(item, depth + 1));
  }
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value)) {
    out[k] = SENSITIVE_KEY_RE.test(k)
      ? '[REDACTED]'
      : scrubRecord(v, depth + 1);
  }
  return out;
}

/** Strips sensitive headers, query strings, user PII, and secrets before sending. */
export function scrubSentryEvent(event: ErrorEvent): ErrorEvent {
  delete event.user;
  if (event.request) {
    if (event.request.headers) {
      const cleaned: Record<string, string> = {};
      for (const [k, v] of Object.entries(event.request.headers)) {
        cleaned[k] = SENSITIVE_HEADER_RE.test(k) ? '[REDACTED]' : String(v);
      }
      event.request.headers = cleaned;
    }
    if (event.request.url) {
      event.request.url = redactSentryText(
        event.request.url.split(/[?#]/)[0] ?? ''
      );
    }
    delete event.request.query_string;
    delete event.request.cookies;
    delete event.request.data;
  }
  if (event.extra) {
    event.extra = scrubRecord(event.extra) as Record<string, unknown>;
  }
  if (event.contexts) {
    event.contexts = scrubRecord(event.contexts) as ErrorEvent['contexts'];
  }
  if (event.tags) {
    event.tags = scrubRecord(event.tags) as typeof event.tags;
  }
  if (event.message) {
    event.message = redactSentryText(event.message);
  }
  if (event.logentry?.message) {
    event.logentry.message = redactSentryText(event.logentry.message);
  }
  if (event.exception?.values) {
    event.exception.values = event.exception.values.map((exception) => ({
      ...exception,
      value: exception.value
        ? redactSentryText(exception.value)
        : exception.value,
    }));
  }
  if (event.breadcrumbs) {
    event.breadcrumbs = event.breadcrumbs.map((b) => ({
      ...b,
      message: b.message ? redactSentryText(b.message) : b.message,
      data: b.data
        ? (scrubRecord(b.data) as Record<string, unknown>)
        : undefined,
    }));
  }
  return event;
}

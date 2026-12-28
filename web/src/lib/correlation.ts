export const CORRELATION_ID_HEADER = 'X-Correlation-ID';
export const REQUEST_ID_HEADER = 'X-Request-ID';
export const SAFE_CORRELATION_ID_RE = /^[A-Za-z0-9._-]{1,64}$/;

let installed = false;

export function createCorrelationId(): string {
  if (typeof globalThis.crypto?.randomUUID === 'function') {
    return globalThis.crypto.randomUUID();
  }
  return `eg-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function safeHeader(value: string | null): string | null {
  const trimmed = value?.trim();
  return trimmed && SAFE_CORRELATION_ID_RE.test(trimmed) ? trimmed : null;
}

export function withCorrelationHeaders(
  headersInit?: HeadersInit,
  input?: RequestInfo | URL
): Headers {
  const headers = new Headers(
    headersInit ?? (typeof Request !== 'undefined' && input instanceof Request ? input.headers : undefined)
  );
  const requestId = safeHeader(headers.get(REQUEST_ID_HEADER)) ?? createCorrelationId();
  const correlationId = safeHeader(headers.get(CORRELATION_ID_HEADER)) ?? requestId;
  headers.set(REQUEST_ID_HEADER, requestId);
  headers.set(CORRELATION_ID_HEADER, correlationId);
  return headers;
}

export function installCorrelationFetch(): void {
  if (typeof window === 'undefined' || installed) return;
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const headers = withCorrelationHeaders(init?.headers, input);
    return originalFetch(input, { ...init, headers });
  };
  installed = true;
}

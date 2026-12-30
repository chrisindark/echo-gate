import ky from 'ky';

function generateCorrelationId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

/**
 * Shared HTTP client powered by `ky` with timeout, retry on transient failures,
 * and automatic `X-Correlation-ID` propagation.
 */
export function createHttpClient(options: {
  prefix?: string;
  timeoutMs?: number;
  throwHttpErrors?: boolean;
  headers?: Record<string, string>;
  getToken?: () => Promise<string | null> | string | null;
} = {}) {
  return ky.create({
    prefix: options.prefix,
    timeout: options.timeoutMs ?? 15_000,
    throwHttpErrors: options.throwHttpErrors ?? true,
    headers: options.headers,
    retry: {
      limit: 2,
      methods: ['get', 'head', 'options'],
      statusCodes: [408, 429, 502, 503, 504],
    },
    hooks: {
      beforeRequest: [
        async ({ request }) => {
          if (!request.headers.has('X-Correlation-ID')) {
            request.headers.set('X-Correlation-ID', generateCorrelationId());
          }
          if (options.getToken && !request.headers.has('Authorization')) {
            const token = await options.getToken();
            if (token) {
              request.headers.set('Authorization', `Bearer ${token}`);
            }
          }
        },
      ],
    },
  });
}

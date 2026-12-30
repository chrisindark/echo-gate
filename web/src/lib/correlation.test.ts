import { describe, expect, it, vi } from 'vitest';
import {
  CORRELATION_ID_HEADER,
  REQUEST_ID_HEADER,
  SAFE_CORRELATION_ID_RE,
  createCorrelationId,
  installCorrelationFetch,
  withCorrelationHeaders,
} from './correlation';

const FIXED_UUID = '12345678-1234-4234-8234-123456789abc' as const;

describe('correlation constants', () => {
  it('exports the expected header names', () => {
    expect(CORRELATION_ID_HEADER).toBe('X-Correlation-ID');
    expect(REQUEST_ID_HEADER).toBe('X-Request-ID');
  });

  it('accepts representative safe correlation IDs', () => {
    const values = [
      FIXED_UUID,
      'abc.def_123-456',
      'A'.repeat(64),
      'eg-lm3abc-9f8e7d6c',
      'simple',
    ];
    for (const value of values) {
      expect(SAFE_CORRELATION_ID_RE.test(value)).toBe(true);
    }
  });

  it('rejects empty, oversized, whitespace, punctuation, newline, and non-ASCII values', () => {
    const values = [
      '',
      'x'.repeat(65),
      'has space',
      'bad;id',
      'line\nbreak',
      'tab\tid',
      'café',
      'id/with/slash',
    ];
    for (const value of values) {
      expect(SAFE_CORRELATION_ID_RE.test(value)).toBe(false);
    }
  });
});

describe('createCorrelationId', () => {
  it('returns a non-empty safe identifier', () => {
    const id = createCorrelationId();
    expect(typeof id).toBe('string');
    expect(id.length).toBeGreaterThan(0);
    expect(SAFE_CORRELATION_ID_RE.test(id)).toBe(true);
  });

  it('uses crypto.randomUUID when available', () => {
    const spy = vi
      .spyOn(globalThis.crypto, 'randomUUID')
      .mockReturnValue(FIXED_UUID);
    try {
      expect(createCorrelationId()).toBe(FIXED_UUID);
    } finally {
      spy.mockRestore();
    }
  });

  it('falls back to an eg- prefixed safe identifier when randomUUID is unavailable', () => {
    const hasOwn = Object.prototype.hasOwnProperty.call(
      globalThis.crypto,
      'randomUUID'
    );
    const original = Object.getOwnPropertyDescriptor(
      globalThis.crypto,
      'randomUUID'
    );
    try {
      Object.defineProperty(globalThis.crypto, 'randomUUID', {
        value: undefined,
        configurable: true,
        writable: true,
      });
      const id = createCorrelationId();
      expect(id.startsWith('eg-')).toBe(true);
      expect(SAFE_CORRELATION_ID_RE.test(id)).toBe(true);
    } finally {
      if (hasOwn && original) {
        Object.defineProperty(globalThis.crypto, 'randomUUID', original);
      } else {
        Reflect.deleteProperty(globalThis.crypto, 'randomUUID');
      }
    }
  });
});

describe('withCorrelationHeaders', () => {
  it('generates matching safe request and correlation IDs when called without args', () => {
    const headers = withCorrelationHeaders();
    const requestId = headers.get(REQUEST_ID_HEADER);
    const correlationId = headers.get(CORRELATION_ID_HEADER);
    expect(requestId).toBeTruthy();
    expect(correlationId).toBe(requestId);
    expect(SAFE_CORRELATION_ID_RE.test(requestId ?? '')).toBe(true);
    expect(SAFE_CORRELATION_ID_RE.test(correlationId ?? '')).toBe(true);
  });

  it('preserves valid incoming IDs from a plain object', () => {
    const headers = withCorrelationHeaders({
      [REQUEST_ID_HEADER]: 'req-123',
      [CORRELATION_ID_HEADER]: 'corr-456',
    });
    expect(headers.get(REQUEST_ID_HEADER)).toBe('req-123');
    expect(headers.get(CORRELATION_ID_HEADER)).toBe('corr-456');
  });

  it('preserves valid incoming IDs from a Headers instance with lowercase keys', () => {
    const input = new Headers({
      'x-request-id': 'req-lower',
      'x-correlation-id': 'corr-lower',
    });
    const headers = withCorrelationHeaders(input);
    expect(headers.get(REQUEST_ID_HEADER)).toBe('req-lower');
    expect(headers.get(CORRELATION_ID_HEADER)).toBe('corr-lower');
  });

  it('trims whitespace around valid incoming values', () => {
    const headers = withCorrelationHeaders({
      [REQUEST_ID_HEADER]: '  req-trim  ',
      [CORRELATION_ID_HEADER]: '  corr-trim  ',
    });
    expect(headers.get(REQUEST_ID_HEADER)).toBe('req-trim');
    expect(headers.get(CORRELATION_ID_HEADER)).toBe('corr-trim');
  });

  it('regenerates unsafe incoming values', () => {
    const unsafe = ['bad id; drop', 'x'.repeat(65), ''];
    for (const value of unsafe) {
      const headers = withCorrelationHeaders({
        [REQUEST_ID_HEADER]: value,
        [CORRELATION_ID_HEADER]: value,
      });
      const requestId = headers.get(REQUEST_ID_HEADER);
      const correlationId = headers.get(CORRELATION_ID_HEADER);
      expect(requestId).not.toBe(value);
      expect(correlationId).not.toBe(value);
      expect(SAFE_CORRELATION_ID_RE.test(requestId ?? '')).toBe(true);
      expect(SAFE_CORRELATION_ID_RE.test(correlationId ?? '')).toBe(true);
      expect(correlationId).toBe(requestId);
    }
  });

  it('defaults the correlation ID to a valid request ID when correlation ID is missing', () => {
    const headers = withCorrelationHeaders({
      [REQUEST_ID_HEADER]: 'req-only',
    });
    expect(headers.get(REQUEST_ID_HEADER)).toBe('req-only');
    expect(headers.get(CORRELATION_ID_HEADER)).toBe('req-only');
  });

  it('does not mutate the caller Headers instance', () => {
    const input = new Headers({
      'x-request-id': 'req-original',
      'x-custom': 'keep-me',
    });
    withCorrelationHeaders(input);
    expect(input.get(REQUEST_ID_HEADER)).toBe('req-original');
    expect(input.get(CORRELATION_ID_HEADER)).toBeNull();
    expect(input.get('x-custom')).toBe('keep-me');
  });

  it('falls back to Request headers when headersInit is undefined', () => {
    const request = new Request('https://example.com/api', {
      headers: {
        [REQUEST_ID_HEADER]: 'req-from-request',
        [CORRELATION_ID_HEADER]: 'corr-from-request',
      },
    });
    const headers = withCorrelationHeaders(undefined, request);
    expect(headers.get(REQUEST_ID_HEADER)).toBe('req-from-request');
    expect(headers.get(CORRELATION_ID_HEADER)).toBe('corr-from-request');
    expect(request.headers.get(REQUEST_ID_HEADER)).toBe('req-from-request');
  });

  it('prefers explicit headersInit over Request headers', () => {
    const request = new Request('https://example.com/api', {
      headers: { [REQUEST_ID_HEADER]: 'req-from-request' },
    });
    const headers = withCorrelationHeaders(
      { [REQUEST_ID_HEADER]: 'req-explicit' },
      request
    );
    expect(headers.get(REQUEST_ID_HEADER)).toBe('req-explicit');
    expect(headers.get(CORRELATION_ID_HEADER)).toBe('req-explicit');
  });
});

describe('installCorrelationFetch', () => {
  it('is a no-op in node and can be called repeatedly', () => {
    expect(typeof window).toBe('undefined');
    expect(() => installCorrelationFetch()).not.toThrow();
    expect(() => installCorrelationFetch()).not.toThrow();
  });
});

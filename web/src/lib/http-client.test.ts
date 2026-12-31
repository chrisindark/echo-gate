import { afterEach, describe, expect, it, vi } from 'vitest';
import { createHttpClient } from './http-client';

interface CapturedRequest {
  url: URL;
  method: string;
  headers: Headers;
}

const captured: CapturedRequest[] = [];

function stubFetch(
  makeResponse: (call: number) => Response | Promise<Response> = () =>
    new Response('ok')
) {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const request =
        input instanceof Request ? input : new Request(input, init);
      captured.push({
        url: new URL(request.url),
        method: request.method,
        headers: new Headers(request.headers),
      });
      return makeResponse(captured.length);
    }
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  captured.length = 0;
});

describe('createHttpClient', () => {
  it('prefixes request URLs with the configured prefix', async () => {
    stubFetch();
    const client = createHttpClient({
      prefix: 'https://api.example.test/api/v1',
    });

    await client.get('users');

    expect(captured).toHaveLength(1);
    expect(captured[0].url.origin).toBe('https://api.example.test');
    expect(captured[0].url.pathname).toBe('/api/v1/users');
  });

  it('generates a fresh X-Correlation-ID when none is supplied', async () => {
    stubFetch();
    const client = createHttpClient();

    await client.get('https://api.example.test/first');
    await client.get('https://api.example.test/second');

    expect(captured).toHaveLength(2);
    const first = captured[0].headers.get('X-Correlation-ID');
    const second = captured[1].headers.get('X-Correlation-ID');
    expect(first).toBeTruthy();
    expect(second).toBeTruthy();
    expect(first).not.toBe(second);
  });

  it('preserves a caller-supplied X-Correlation-ID header unchanged', async () => {
    stubFetch();
    const client = createHttpClient();

    await client.get('https://api.example.test/users', {
      headers: { 'X-Correlation-ID': 'caller-correlation-id' },
    });

    expect(captured[0].headers.get('X-Correlation-ID')).toBe(
      'caller-correlation-id'
    );
  });

  it('sets Authorization from getToken when it returns a string', async () => {
    stubFetch();
    const client = createHttpClient({
      getToken: async () => 'secret-token',
    });

    await client.get('https://api.example.test/users');

    expect(captured[0].headers.get('Authorization')).toBe(
      'Bearer secret-token'
    );
  });

  it.each([null, undefined])(
    'omits Authorization when getToken returns %p',
    async (token) => {
      stubFetch();
      const client = createHttpClient({
        getToken: async () => token as unknown as string | null,
      });

      await client.get('https://api.example.test/users');

      expect(captured[0].headers.has('Authorization')).toBe(false);
    }
  );

  it('does not overwrite an existing Authorization header', async () => {
    stubFetch();
    const client = createHttpClient({
      getToken: async () => 'from-get-token',
    });

    await client.get('https://api.example.test/users', {
      headers: { Authorization: 'Bearer preexisting-token' },
    });

    expect(captured[0].headers.get('Authorization')).toBe(
      'Bearer preexisting-token'
    );
  });

  it('sends extra static headers from options', async () => {
    stubFetch();
    const client = createHttpClient({
      headers: {
        'X-Client': 'echo-gate-web',
        'X-Environment': 'test',
      },
    });

    await client.get('https://api.example.test/users');

    expect(captured[0].headers.get('X-Client')).toBe('echo-gate-web');
    expect(captured[0].headers.get('X-Environment')).toBe('test');
  });

  it('throws on a non-retryable 500 POST by default', async () => {
    stubFetch(() => new Response('server error', { status: 500 }));
    const client = createHttpClient();

    await expect(
      client.post('https://api.example.test/fail')
    ).rejects.toThrow();
  });

  it('resolves with the response when throwHttpErrors is false', async () => {
    stubFetch(() => new Response('server error', { status: 500 }));
    const client = createHttpClient({ throwHttpErrors: false });

    const response = await client.post('https://api.example.test/fail');

    expect(response.status).toBe(500);
  });

  it('does not retry a POST that returns 503', async () => {
    const fetchMock = stubFetch(
      () => new Response('unavailable', { status: 503 })
    );
    const client = createHttpClient();

    await expect(
      client.post('https://api.example.test/fail')
    ).rejects.toThrow();

    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('retries a GET that returns 503 once and then succeeds', async () => {
    vi.useFakeTimers();
    const fetchMock = stubFetch((call) =>
      call === 1
        ? new Response('unavailable', { status: 503 })
        : new Response('ok', { status: 200 })
    );
    const client = createHttpClient();

    const responsePromise = client.get('https://api.example.test/retry');
    await vi.advanceTimersByTimeAsync(2000);
    const response = await responsePromise;

    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

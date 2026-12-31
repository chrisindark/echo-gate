import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  createProviderCredential,
  createUserApiKey,
  getUserProfile,
  listProviderCredentials,
  listUserApiKeys,
  revokeProviderCredential,
  revokeUserApiKey,
  rotateUserApiKey,
  unwrapApiResponse,
} from './user-api';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

function okResponse(response: unknown): Response {
  return jsonResponse({ success: true, response });
}

interface CapturedRequest {
  url: URL;
  method: string;
  headers: Headers;
  body: unknown;
}

const captured: CapturedRequest[] = [];

function stubFetch(makeResponse: () => Response) {
  const fetchMock = vi.fn(
    async (input: RequestInfo | URL, init?: RequestInit) => {
      const request =
        input instanceof Request ? input : new Request(input, init);
      const text = await request.clone().text();
      captured.push({
        url: new URL(request.url),
        method: request.method,
        headers: new Headers(request.headers),
        body: text ? JSON.parse(text) : null,
      });
      return makeResponse();
    }
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  captured.length = 0;
});

describe('unwrapApiResponse', () => {
  it('returns body.response on a 2xx JSON body', async () => {
    await expect(
      unwrapApiResponse(okResponse({ user_id: 'u1' }))
    ).resolves.toEqual({ user_id: 'u1' });
  });

  it('throws the FastAPI string detail on a non-ok response', async () => {
    await expect(
      unwrapApiResponse(jsonResponse({ detail: 'quota exceeded' }, 400))
    ).rejects.toThrow('quota exceeded');
  });

  it('throws the nested message from an object detail', async () => {
    await expect(
      unwrapApiResponse(
        jsonResponse({ detail: { message: 'provider failed' } }, 400)
      )
    ).rejects.toThrow('provider failed');
  });

  it('throws the first validation msg from a detail array', async () => {
    await expect(
      unwrapApiResponse(
        jsonResponse({ detail: [{ msg: 'field required' }] }, 400)
      )
    ).rejects.toThrow('field required');
  });

  it('falls back to status message for a non-JSON error body', async () => {
    const res = new Response('plain text failure', { status: 404 });
    await expect(unwrapApiResponse(res)).rejects.toThrow(
      'Request failed with status 404'
    );
  });

  it('falls back to status message for an empty JSON error object', async () => {
    await expect(
      unwrapApiResponse(jsonResponse({}, 400))
    ).rejects.toThrow('Request failed with status 400');
  });
});

describe('getUserProfile', () => {
  it('hits /api/v1/user/me with bearer auth and organization header', async () => {
    stubFetch(() => okResponse({ user_id: 'u1', tenant_id: 't1' }));

    const profile = await getUserProfile('tok', 42);

    expect(profile).toEqual({ user_id: 'u1', tenant_id: 't1' });
    expect(captured).toHaveLength(1);
    expect(captured[0].url.pathname).toBe('/api/v1/user/me');
    expect(captured[0].method).toBe('GET');
    expect(captured[0].headers.get('Authorization')).toBe('Bearer tok');
    expect(captured[0].headers.get('X-Organization-ID')).toBe('42');
  });

  it('trims whitespace from the organization id', async () => {
    stubFetch(() => okResponse({ user_id: 'u1', tenant_id: 't1' }));

    await getUserProfile('tok', '  42  ');

    expect(captured[0].headers.get('X-Organization-ID')).toBe('42');
  });

  it.each(['', null, undefined])(
    'omits X-Organization-ID for %p organization id',
    async (orgId) => {
      stubFetch(() => okResponse({ user_id: 'u1', tenant_id: 't1' }));

      await getUserProfile('tok', orgId);

      expect(captured[0].headers.has('X-Organization-ID')).toBe(false);
    }
  );

  it('includes an automatic X-Correlation-ID header', async () => {
    stubFetch(() => okResponse({ user_id: 'u1', tenant_id: 't1' }));

    await getUserProfile('tok', 42);

    const correlationId = captured[0].headers.get('X-Correlation-ID');
    expect(correlationId).toBeTruthy();
  });
});

describe('listUserApiKeys', () => {
  it('serializes skip and limit into the query string', async () => {
    stubFetch(() => okResponse([]));

    await listUserApiKeys('tok', 5, 20);

    expect(captured[0].url.pathname).toBe('/api/v1/user/api-keys');
    expect(captured[0].url.searchParams.get('skip')).toBe('5');
    expect(captured[0].url.searchParams.get('limit')).toBe('20');
  });

  it('defaults to skip=0 and limit=100', async () => {
    stubFetch(() => okResponse([]));

    await listUserApiKeys('tok');

    expect(captured[0].url.searchParams.get('skip')).toBe('0');
    expect(captured[0].url.searchParams.get('limit')).toBe('100');
  });
});

describe('createUserApiKey', () => {
  it('POSTs the name as JSON to /api/v1/user/api-keys', async () => {
    stubFetch(() => okResponse({ id: 1, name: 'ci', api_key: 'secret' }));

    await createUserApiKey('tok', 'ci');

    expect(captured[0].url.pathname).toBe('/api/v1/user/api-keys');
    expect(captured[0].method).toBe('POST');
    expect(captured[0].headers.get('content-type')).toContain(
      'application/json'
    );
    expect(captured[0].body).toEqual({ name: 'ci' });
  });
});

describe('rotateUserApiKey', () => {
  it('POSTs the requested grace_hours to the rotate endpoint', async () => {
    stubFetch(() => okResponse({ new_key: {}, expiring_key: {} }));

    await rotateUserApiKey('tok', 7, 12);

    expect(captured[0].url.pathname).toBe('/api/v1/user/api-keys/7/rotate');
    expect(captured[0].method).toBe('POST');
    expect(captured[0].body).toEqual({ grace_hours: 12 });
  });

  it('defaults grace_hours to 24', async () => {
    stubFetch(() => okResponse({ new_key: {}, expiring_key: {} }));

    await rotateUserApiKey('tok', 7);

    expect(captured[0].body).toEqual({ grace_hours: 24 });
  });
});

describe('revokeUserApiKey', () => {
  it('DELETEs the key and resolves undefined', async () => {
    stubFetch(() => okResponse(null));

    const result = await revokeUserApiKey('tok', 7);

    expect(result).toBeUndefined();
    expect(captured[0].url.pathname).toBe('/api/v1/user/api-keys/7');
    expect(captured[0].method).toBe('DELETE');
  });
});

describe('provider credentials', () => {
  it('lists credentials via GET /api/v1/user/provider-credentials', async () => {
    stubFetch(() => okResponse([]));

    await listProviderCredentials('tok');

    expect(captured[0].url.pathname).toBe('/api/v1/user/provider-credentials');
    expect(captured[0].method).toBe('GET');
  });

  it('creates a credential with the payload sent verbatim', async () => {
    stubFetch(() => okResponse({ id: 1, provider: 'openai' }));
    const payload = {
      provider: 'openai',
      label: 'Prod',
      api_key: 'sk-test',
    };

    await createProviderCredential('tok', payload);

    expect(captured[0].url.pathname).toBe('/api/v1/user/provider-credentials');
    expect(captured[0].method).toBe('POST');
    expect(captured[0].body).toEqual(payload);
  });

  it('revokes a credential via DELETE and resolves undefined', async () => {
    stubFetch(() => okResponse(null));

    const result = await revokeProviderCredential('tok', 9);

    expect(result).toBeUndefined();
    expect(captured[0].url.pathname).toBe(
      '/api/v1/user/provider-credentials/9'
    );
    expect(captured[0].method).toBe('DELETE');
  });
});

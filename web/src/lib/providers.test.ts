import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { API_ROOT } from './api';
import type { BackendModelInfo } from './providers';
import {
  AUTO_PROVIDER_ID,
  DEFAULT_ALIAS_ID,
  buildAuthHeaders,
  fetchModelCatalog,
  formatProviderLabel,
  resolveDefaultModel,
  resolveDefaultProvider,
} from './providers';

interface FakeResponse {
  ok: boolean;
  status: number;
  json: () => Promise<unknown>;
}

function model(
  id: string,
  overrides: Partial<BackendModelInfo> = {}
): BackendModelInfo {
  return {
    id,
    object: 'model',
    created: 0,
    owned_by: 'groq',
    available: true,
    enabled: true,
    providers: [],
    context_window: 0,
    targets: null,
    ...overrides,
  };
}

function jsonResponse(body: unknown, status = 200): FakeResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('buildAuthHeaders', () => {
  it('prefers Bearer JWT + X-Organization-ID when signed in with an active org', () => {
    expect(buildAuthHeaders('eg_personal_key', 'jwt_token', 42)).toEqual({
      Authorization: 'Bearer jwt_token',
      'X-Organization-ID': '42',
    });
  });

  it('uses X-API-Key over Bearer when no organization is selected', () => {
    expect(buildAuthHeaders('eg_key', 'jwt_token', null)).toEqual({
      'X-API-Key': 'eg_key',
    });
  });

  it('falls back to Bearer JWT in personal mode when no API key is configured', () => {
    expect(buildAuthHeaders('', 'jwt_token', null)).toEqual({
      Authorization: 'Bearer jwt_token',
    });
  });

  it('ignores organizationId when not signed in', () => {
    expect(buildAuthHeaders('eg_key', null, 42)).toEqual({
      'X-API-Key': 'eg_key',
    });
    expect(buildAuthHeaders(null, null, 42)).toEqual({});
  });
});

describe('resolveDefaultProvider', () => {
  it('prefers the auto provider when present', () => {
    expect(resolveDefaultProvider(['groq', AUTO_PROVIDER_ID])).toBe(
      AUTO_PROVIDER_ID
    );
    expect(AUTO_PROVIDER_ID).toBe('auto');
  });

  it('falls back to the first provider when auto is absent', () => {
    expect(resolveDefaultProvider(['openai', 'groq'])).toBe('openai');
  });

  it('returns an empty string for an empty list', () => {
    expect(resolveDefaultProvider([])).toBe('');
  });
});

describe('resolveDefaultModel', () => {
  it('prefers the default alias when present', () => {
    expect(resolveDefaultModel(['gpt-4o', DEFAULT_ALIAS_ID])).toBe(
      DEFAULT_ALIAS_ID
    );
    expect(DEFAULT_ALIAS_ID).toBe('cheap');
  });

  it('falls back to the first model when the alias is absent', () => {
    expect(resolveDefaultModel(['gpt-4o', 'llama-3'])).toBe('gpt-4o');
  });

  it('returns an empty string for an empty list', () => {
    expect(resolveDefaultModel([])).toBe('');
  });
});

describe('formatProviderLabel', () => {
  it('labels the auto provider as routing aliases', () => {
    expect(formatProviderLabel(AUTO_PROVIDER_ID)).toBe(
      'auto (routing aliases)'
    );
  });

  it('returns non-auto provider labels unchanged', () => {
    expect(formatProviderLabel('groq')).toBe('groq');
    expect(formatProviderLabel('google-genai')).toBe('google-genai');
  });
});

describe('fetchModelCatalog', () => {
  it('fetches the models endpoint with auth headers and abort signal', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ object: 'list', data: [] })
    );
    const controller = new AbortController();

    await fetchModelCatalog({
      apiKey: 'eg_key',
      accessToken: 'jwt_token',
      organizationId: 42,
      signal: controller.signal,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(`${API_ROOT}/api/v1/models`);
    expect(init.headers).toEqual(
      buildAuthHeaders('eg_key', 'jwt_token', 42)
    );
    expect(init.signal).toBe(controller.signal);
  });

  it('buckets routing alias models under auto', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        object: 'list',
        data: [
          model('cheap', { owned_by: 'echo-gate' }),
          model('smart', {
            owned_by: 'groq',
            targets: [
              {
                service: 'openai',
                model: 'gpt-4o',
                available: true,
                enabled: true,
              },
            ],
          }),
        ],
      })
    );

    const catalog = await fetchModelCatalog();

    expect(catalog.providers).toEqual([AUTO_PROVIDER_ID]);
    expect(catalog.modelsByProvider[AUTO_PROVIDER_ID]).toEqual([
      'cheap',
      'smart',
    ]);
    expect(catalog.modelMetadata.cheap.owned_by).toBe('echo-gate');
    expect(catalog.modelMetadata.smart.targets).toHaveLength(1);
  });

  it('buckets normal models by owned_by and falls back to providers or default', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        object: 'list',
        data: [
          model('llama', { owned_by: 'groq' }),
          model('fallback-provider', {
            owned_by: '',
            providers: ['openrouter', 'groq'],
          }),
          model('fallback-default', { owned_by: '', providers: [] }),
        ],
      })
    );

    const catalog = await fetchModelCatalog();

    expect(catalog.modelsByProvider).toEqual({
      groq: ['llama'],
      openrouter: ['fallback-provider'],
      default: ['fallback-default'],
    });
    expect(catalog.providers).toEqual([
      'groq',
      'openrouter',
      'default',
    ]);
    expect(catalog.modelMetadata['fallback-default'].id).toBe(
      'fallback-default'
    );
  });

  it('lists duplicate model ids in the same bucket only once', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        object: 'list',
        data: [
          model('cheap', { owned_by: 'echo-gate' }),
          model('cheap', { owned_by: 'echo-gate' }),
        ],
      })
    );

    const catalog = await fetchModelCatalog();

    expect(catalog.modelsByProvider[AUTO_PROVIDER_ID]).toEqual(['cheap']);
  });

  it('orders providers by the known order, then unknown providers alphabetically', async () => {
    const entries = [
      model('m-ollama', { owned_by: 'ollama' }),
      model('m-zeta', { owned_by: 'zeta-unknown' }),
      model('m-auto', { owned_by: 'echo-gate' }),
      model('m-openai', { owned_by: 'openai' }),
      model('m-alpha', { owned_by: 'alpha-unknown' }),
      model('m-groq', { owned_by: 'groq' }),
      model('m-claude', { owned_by: 'claude' }),
      model('m-gemini', { owned_by: 'gemini' }),
      model('m-openrouter', { owned_by: 'openrouter' }),
      model('m-anthropic', { owned_by: 'anthropic' }),
      model('m-google', { owned_by: 'google-genai' }),
    ];
    fetchMock.mockResolvedValue(
      jsonResponse({ object: 'list', data: entries })
    );

    const catalog = await fetchModelCatalog();

    expect(catalog.providers).toEqual([
      'auto',
      'groq',
      'openrouter',
      'google-genai',
      'gemini',
      'openai',
      'claude',
      'anthropic',
      'ollama',
      'alpha-unknown',
      'zeta-unknown',
    ]);
  });

  it('returns an empty catalog when payload.data is absent or not an array', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ object: 'list' })
    );
    await expect(fetchModelCatalog()).resolves.toEqual({
      providers: [],
      modelsByProvider: {},
      modelMetadata: {},
    });

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ object: 'list', data: 'not-an-array' })
    );
    await expect(fetchModelCatalog()).resolves.toEqual({
      providers: [],
      modelsByProvider: {},
      modelMetadata: {},
    });
  });

  it('rejects with the backend detail message for JSON error bodies', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: 'models unavailable' }, 500)
    );

    await expect(fetchModelCatalog()).rejects.toThrow('models unavailable');
  });

  it('rejects with an HTTP status message for non-JSON error bodies', async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => {
        throw new SyntaxError('Unexpected token');
      },
    });

    await expect(fetchModelCatalog()).rejects.toThrow(
      'Failed to load models (HTTP 500)'
    );
  });
});

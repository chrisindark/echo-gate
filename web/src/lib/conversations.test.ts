import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { API_ROOT } from './api';
import {
  createConversation,
  deleteConversation,
  fetchConversations,
  getConversation,
  updateConversationMessage,
  updateConversationTitle,
} from './conversations';

interface FakeResponse {
  ok: boolean;
  status: number;
  json: () => Promise<unknown>;
  text: () => Promise<string>;
}

interface CapturedRequest {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
}

function jsonResponse(body: unknown, status = 200): FakeResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

function errorResponse(status: number, body = ''): FakeResponse {
  return {
    ok: false,
    status,
    json: async () => ({}),
    text: async () => body,
  };
}

let respond: () => FakeResponse = () => jsonResponse({});
const captured: CapturedRequest[] = [];

const mockFetch = vi.fn(
  async (input: RequestInfo | URL, init?: RequestInit) => {
    const rawBody = init?.body;
    const body =
      typeof rawBody === 'string' && rawBody ? JSON.parse(rawBody) : null;
    captured.push({
      url:
        typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url,
      method: init?.method ?? 'GET',
      headers: (init?.headers ?? {}) as Record<string, string>,
      body,
    });
    return respond();
  }
);

beforeEach(() => {
  respond = () => jsonResponse({});
  captured.length = 0;
  mockFetch.mockClear();
  vi.stubGlobal('fetch', mockFetch);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('fetchConversations', () => {
  it('GETs the conversations endpoint with auth headers', async () => {
    const list = [
      {
        id: 'c1',
        user_id: 'u1',
        title: null,
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
      },
    ];
    respond = () => jsonResponse({ response: list });

    const result = await fetchConversations('api-key');

    expect(result).toEqual(list);
    expect(captured[0].url).toBe(`${API_ROOT}/api/v1/conversations`);
    expect(captured[0].method).toBe('GET');
    expect(captured[0].headers['X-API-Key']).toBe('api-key');
  });

  it('unwraps json.response when present', async () => {
    const list = [{ id: 'c1' }];
    respond = () => jsonResponse({ response: list, data: [{ id: 'other' }] });

    await expect(fetchConversations()).resolves.toEqual(list);
  });

  it('falls back to json.data when response is absent', async () => {
    const list = [{ id: 'c2' }];
    respond = () => jsonResponse({ data: list });

    await expect(fetchConversations()).resolves.toEqual(list);
  });

  it('returns an empty array when both response and data are absent', async () => {
    respond = () => jsonResponse({});

    await expect(fetchConversations()).resolves.toEqual([]);
  });

  it('throws with status and body text on a non-ok response', async () => {
    respond = () => errorResponse(503, 'upstream down');

    await expect(fetchConversations()).rejects.toThrow(
      'Failed to fetch conversations: 503 upstream down'
    );
  });

  it('throws with empty error text when res.text() rejects', async () => {
    respond = () => ({
      ok: false,
      status: 500,
      json: async () => ({}),
      text: () => Promise.reject(new Error('body unavailable')),
    });

    await expect(fetchConversations()).rejects.toThrow(
      'Failed to fetch conversations: 500 '
    );
  });
});

describe('createConversation', () => {
  it('POSTs JSON with a default title when omitted', async () => {
    const created = { id: 'c1', title: 'New Conversation' };
    respond = () => jsonResponse({ response: created });

    const result = await createConversation(undefined, 'api-key');

    expect(result).toEqual(created);
    expect(captured[0].url).toBe(`${API_ROOT}/api/v1/conversations`);
    expect(captured[0].method).toBe('POST');
    expect(captured[0].headers['Content-Type']).toBe('application/json');
    expect(captured[0].headers['X-API-Key']).toBe('api-key');
    expect(captured[0].body).toEqual({ title: 'New Conversation' });
  });

  it('defaults title to New Conversation for an empty string', async () => {
    respond = () => jsonResponse({ response: { id: 'c1' } });

    await createConversation('', 'api-key');

    expect(captured[0].body).toEqual({ title: 'New Conversation' });
  });

  it('preserves an explicit title', async () => {
    respond = () => jsonResponse({ response: { id: 'c1' } });

    await createConversation('My chat', 'api-key');

    expect(captured[0].body).toEqual({ title: 'My chat' });
  });

  it('unwraps json.response and json.data', async () => {
    respond = () => jsonResponse({ response: { id: 'c1' } });
    await expect(createConversation('a')).resolves.toEqual({ id: 'c1' });

    respond = () => jsonResponse({ data: { id: 'c2' } });
    await expect(createConversation('b')).resolves.toEqual({ id: 'c2' });
  });

  it('throws with status and text on a non-ok response', async () => {
    respond = () => errorResponse(400, 'invalid title');

    await expect(createConversation('a')).rejects.toThrow(
      'Failed to create conversation: 400 invalid title'
    );
  });
});

describe('getConversation', () => {
  it('GETs the conversation by id and unwraps the payload', async () => {
    const conversation = { id: 'c1', messages: [] };
    respond = () => jsonResponse({ response: conversation });

    const result = await getConversation('c1', 'api-key');

    expect(result).toEqual(conversation);
    expect(captured[0].url).toBe(`${API_ROOT}/api/v1/conversations/c1`);
    expect(captured[0].method).toBe('GET');
    expect(captured[0].headers['X-API-Key']).toBe('api-key');
  });

  it('unwraps json.response and json.data', async () => {
    respond = () => jsonResponse({ response: { id: 'c1' } });
    await expect(getConversation('c1')).resolves.toEqual({ id: 'c1' });

    respond = () => jsonResponse({ data: { id: 'c2' } });
    await expect(getConversation('c2')).resolves.toEqual({ id: 'c2' });
  });

  it('throws with status and text on a non-ok response', async () => {
    respond = () => errorResponse(404, 'not found');

    await expect(getConversation('missing')).rejects.toThrow(
      'Failed to load conversation: 404 not found'
    );
  });
});

describe('updateConversationTitle', () => {
  it('PATCHes the conversation title as JSON', async () => {
    const updated = { id: 'c1', title: 'Renamed' };
    respond = () => jsonResponse({ response: updated });

    const result = await updateConversationTitle('c1', 'Renamed', 'api-key');

    expect(result).toEqual(updated);
    expect(captured[0].url).toBe(`${API_ROOT}/api/v1/conversations/c1`);
    expect(captured[0].method).toBe('PATCH');
    expect(captured[0].headers['Content-Type']).toBe('application/json');
    expect(captured[0].headers['X-API-Key']).toBe('api-key');
    expect(captured[0].body).toEqual({ title: 'Renamed' });
  });

  it('unwraps json.response and json.data', async () => {
    respond = () => jsonResponse({ response: { id: 'c1', title: 'a' } });
    await expect(updateConversationTitle('c1', 'a')).resolves.toEqual({
      id: 'c1',
      title: 'a',
    });

    respond = () => jsonResponse({ data: { id: 'c1', title: 'b' } });
    await expect(updateConversationTitle('c1', 'b')).resolves.toEqual({
      id: 'c1',
      title: 'b',
    });
  });

  it('throws with status and text on a non-ok response', async () => {
    respond = () => errorResponse(403, 'forbidden');

    await expect(updateConversationTitle('c1', 'x')).rejects.toThrow(
      'Failed to update conversation: 403 forbidden'
    );
  });
});

describe('updateConversationMessage', () => {
  it('PATCHes the message content as JSON', async () => {
    const updated = { id: 'm1', content: 'edited' };
    respond = () => jsonResponse({ response: updated });

    const result = await updateConversationMessage(
      'c1',
      'm1',
      'edited',
      'api-key'
    );

    expect(result).toEqual(updated);
    expect(captured[0].url).toBe(
      `${API_ROOT}/api/v1/conversations/c1/messages/m1`
    );
    expect(captured[0].method).toBe('PATCH');
    expect(captured[0].headers['Content-Type']).toBe('application/json');
    expect(captured[0].headers['X-API-Key']).toBe('api-key');
    expect(captured[0].body).toEqual({ content: 'edited' });
  });

  it('unwraps json.response and json.data', async () => {
    respond = () => jsonResponse({ response: { id: 'm1' } });
    await expect(updateConversationMessage('c1', 'm1', 'a')).resolves.toEqual({
      id: 'm1',
    });

    respond = () => jsonResponse({ data: { id: 'm2' } });
    await expect(updateConversationMessage('c1', 'm2', 'b')).resolves.toEqual({
      id: 'm2',
    });
  });

  it('throws with status and text on a non-ok response', async () => {
    respond = () => errorResponse(500, 'message failed');

    await expect(updateConversationMessage('c1', 'm1', 'x')).rejects.toThrow(
      'Failed to update message: 500 message failed'
    );
  });
});

describe('deleteConversation', () => {
  it('DELETEs the conversation and returns true on ok', async () => {
    respond = () => jsonResponse({});

    const result = await deleteConversation('c1', 'api-key');

    expect(result).toBe(true);
    expect(captured[0].url).toBe(`${API_ROOT}/api/v1/conversations/c1`);
    expect(captured[0].method).toBe('DELETE');
    expect(captured[0].headers['X-API-Key']).toBe('api-key');
  });

  it('throws with status and text on a non-ok response', async () => {
    respond = () => errorResponse(404, 'not found');

    await expect(deleteConversation('missing')).rejects.toThrow(
      'Failed to delete conversation: 404 not found'
    );
  });
});

describe('auth header propagation', () => {
  it('sends bearer token and organization id without an API key when scoped to an org', async () => {
    respond = () => jsonResponse({ response: [] });

    await fetchConversations(undefined, 'jwt-token', 42);

    const headers = captured[0].headers;
    expect(headers['Authorization']).toBe('Bearer jwt-token');
    expect(headers['X-Organization-ID']).toBe('42');
    expect(headers).not.toHaveProperty('X-API-Key');
  });

  it('sends X-API-Key when authenticated with an API key', async () => {
    respond = () => jsonResponse({ response: [] });

    await fetchConversations('secret-key');

    const headers = captured[0].headers;
    expect(headers['X-API-Key']).toBe('secret-key');
    expect(headers).not.toHaveProperty('Authorization');
  });
});

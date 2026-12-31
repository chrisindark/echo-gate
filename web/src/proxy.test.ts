import { NextRequest } from 'next/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { createServerClient } = vi.hoisted(() => ({
  createServerClient: vi.fn(),
}));

vi.mock('@/lib/env', () => ({
  publicEnv: {
    NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
    NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test',
  },
}));

vi.mock('@supabase/ssr', () => ({ createServerClient }));

import { proxy } from './proxy';

const SUPABASE_URL = 'https://xyz.supabase.co';
const SUPABASE_KEY = 'sb_publishable_test';

type CookieToSet = {
  name: string;
  value: string;
  options?: Record<string, unknown>;
};

type ProxyOptions = {
  cookies: {
    getAll: () => { name: string; value: string }[];
    setAll: (cookiesToSet: CookieToSet[]) => void;
  };
};

function mockAuthUser(user: { id: string } | null) {
  createServerClient.mockReturnValue({
    auth: {
      getUser: vi.fn().mockResolvedValue({ data: { user }, error: null }),
    },
  });
}

function makeRequest(path: string) {
  return new NextRequest(`http://localhost${path}`);
}

function expectPassThrough(response: Response) {
  expect(response.status).toBe(200);
  expect(response.headers.get('location')).toBeNull();
  expect(response.headers.get('x-middleware-next')).toBe('1');
}

async function loadProxyWithEnv(publicEnv: Record<string, string>) {
  vi.resetModules();
  vi.doMock('@/lib/env', () => ({ publicEnv }));
  return import('./proxy');
}

beforeEach(() => {
  createServerClient.mockReset();
  mockAuthUser({ id: 'u1' });
});

afterEach(() => {
  vi.clearAllMocks();
  vi.resetModules();
  vi.doMock('@/lib/env', () => ({
    publicEnv: {
      NEXT_PUBLIC_SUPABASE_URL: SUPABASE_URL,
      NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: SUPABASE_KEY,
    },
  }));
});

describe('proxy', () => {
  it.each(['/settings', '/admin/keys', '/quota'])(
    'passes through authenticated requests to %s',
    async (path) => {
      const response = await proxy(makeRequest(path));

      expectPassThrough(response);
      expect(createServerClient).toHaveBeenCalledTimes(1);
      expect(createServerClient).toHaveBeenCalledWith(
        SUPABASE_URL,
        SUPABASE_KEY,
        expect.any(Object)
      );
    }
  );

  it.each([
    '/settings',
    '/settings/profile',
    '/admin',
    '/admin/cache',
    '/quota',
  ])(
    'redirects unauthenticated requests from %s to /login with next',
    async (path) => {
      mockAuthUser(null);

      const response = await proxy(makeRequest(path));

      expect(response.status).toBe(307);
      const location = new URL(response.headers.get('location') ?? '');
      expect(location.pathname).toBe('/login');
      expect(location.searchParams.get('next')).toBe(path);
    }
  );

  it.each(['/', '/login', '/settingsx', '/quota-extra', '/playground'])(
    'does not redirect unauthenticated requests to %s',
    async (path) => {
      mockAuthUser(null);

      const response = await proxy(makeRequest(path));

      expectPassThrough(response);
    }
  );

  it('preserves the original query string in the next parameter', async () => {
    mockAuthUser(null);

    const response = await proxy(makeRequest('/settings?tab=keys'));

    expect(response.status).toBe(307);
    const location = new URL(response.headers.get('location') ?? '');
    expect(location.pathname).toBe('/login');
    expect(location.searchParams.get('next')).toBe('/settings?tab=keys');
    expect([...location.searchParams.keys()]).toEqual(['next']);
  });

  it('propagates cookies written by setAll to the request and response', async () => {
    const cookiesToSet: CookieToSet[] = [
      { name: 'sb-access-token', value: 'v', options: { path: '/' } },
    ];

    createServerClient.mockImplementation((_url, _key, options) => ({
      auth: {
        getUser: vi.fn(async () => {
          (options as ProxyOptions).cookies.setAll(cookiesToSet);
          return { data: { user: { id: 'u1' } }, error: null };
        }),
      },
    }));

    const request = makeRequest('/settings');
    const response = await proxy(request);

    const options = createServerClient.mock.calls[0]?.[2] as ProxyOptions;
    expect(options.cookies.setAll).toEqual(expect.any(Function));
    expect(request.cookies.get('sb-access-token')?.value).toBe('v');
    expect(response.cookies.get('sb-access-token')?.value).toBe('v');
    expect(response.headers.get('set-cookie')).toContain('sb-access-token=v');
  });
});

describe('proxy with unconfigured Supabase env', () => {
  it.each<[string, Record<string, string>]>([
    ['both are missing', {}],
    [
      'URL is missing',
      { NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test' },
    ],
    [
      'key is missing',
      { NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co' },
    ],
    [
      'URL is empty',
      {
        NEXT_PUBLIC_SUPABASE_URL: '',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test',
      },
    ],
    [
      'key is empty',
      {
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '',
      },
    ],
    [
      'URL is whitespace-only',
      {
        NEXT_PUBLIC_SUPABASE_URL: '   ',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test',
      },
    ],
    [
      'key is whitespace-only',
      {
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '\t\n ',
      },
    ],
  ])(
    'fails open to NextResponse.next for /settings when %s',
    async (_label, publicEnv) => {
      const { proxy: unconfiguredProxy } = await loadProxyWithEnv(publicEnv);

      const response = await unconfiguredProxy(makeRequest('/settings'));

      expectPassThrough(response);
      expect(createServerClient).not.toHaveBeenCalled();
    }
  );
});

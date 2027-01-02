import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PublicEnv } from './env';

type CookieToSet = {
  name: string;
  value: string;
  options?: Record<string, unknown>;
};

type CookieStoreMock = {
  getAll: ReturnType<typeof vi.fn>;
  set: ReturnType<typeof vi.fn>;
};

async function loadSupabaseServerModule(
  publicEnv: PublicEnv,
  {
    createServerClient = vi.fn(),
    cookieStore = {
      getAll: vi.fn().mockReturnValue([]),
      set: vi.fn(),
    },
    cookies = vi.fn().mockResolvedValue(cookieStore),
  }: {
    createServerClient?: ReturnType<typeof vi.fn>;
    cookieStore?: CookieStoreMock;
    cookies?: ReturnType<typeof vi.fn>;
  } = {}
) {
  vi.resetModules();
  vi.doMock('./env', () => ({ publicEnv }));
  vi.doMock('@supabase/ssr', () => ({ createServerClient }));
  vi.doMock('next/headers', () => ({ cookies }));
  const supabaseServer = await import('./supabase-server');
  return { supabaseServer, createServerClient, cookieStore, cookies };
}

afterEach(() => {
  vi.clearAllMocks();
  vi.resetModules();
  vi.doUnmock('./env');
  vi.doUnmock('@supabase/ssr');
  vi.doUnmock('next/headers');
});

describe('createSupabaseServerClient', () => {
  it.each<[string, PublicEnv]>([
    ['both are missing', {}],
    [
      'URL is missing',
      { NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123' },
    ],
    [
      'key is missing',
      { NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co' },
    ],
    [
      'URL is empty',
      {
        NEXT_PUBLIC_SUPABASE_URL: '',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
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
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
      },
    ],
    [
      'key is whitespace-only',
      {
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '\t\n ',
      },
    ],
  ])('returns null without creating a client when %s', async (_label, env) => {
    const { supabaseServer, createServerClient } =
      await loadSupabaseServerModule(env);

    expect(await supabaseServer.createSupabaseServerClient()).toBeNull();
    expect(createServerClient).not.toHaveBeenCalled();
  });

  it('creates the client with trimmed URL and publishable key', async () => {
    const sentinel = { marker: 'supabase-server-client' };
    const createServerClient = vi.fn().mockReturnValue(sentinel);
    const { supabaseServer } = await loadSupabaseServerModule(
      {
        NEXT_PUBLIC_SUPABASE_URL: '  https://xyz.supabase.co  ',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '  sb_publishable_123  ',
      },
      { createServerClient }
    );

    const client = await supabaseServer.createSupabaseServerClient();

    expect(client).toBe(sentinel);
    expect(createServerClient).toHaveBeenCalledTimes(1);
    expect(createServerClient).toHaveBeenCalledWith(
      'https://xyz.supabase.co',
      'sb_publishable_123',
      expect.any(Object)
    );
  });

  it('forwards cookie reads and writes through the cookie adapter', async () => {
    const entries = [
      { name: 'sb-access-token', value: 'access' },
      { name: 'sb-refresh-token', value: 'refresh' },
    ];
    const cookieStore = {
      getAll: vi.fn().mockReturnValue(entries),
      set: vi.fn(),
    };
    const createServerClient = vi.fn();
    const { supabaseServer } = await loadSupabaseServerModule(
      {
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
      },
      { createServerClient, cookieStore }
    );

    await supabaseServer.createSupabaseServerClient();

    const options = createServerClient.mock.calls[0]?.[2] as {
      cookies: {
        getAll: () => unknown;
        setAll: (cookiesToSet: CookieToSet[]) => void;
      };
    };

    expect(options.cookies.getAll()).toEqual(entries);
    expect(cookieStore.getAll).toHaveBeenCalledTimes(1);

    const cookiesToSet: CookieToSet[] = [
      {
        name: 'sb-access-token',
        value: 'new-access',
        options: { path: '/', httpOnly: true },
      },
      {
        name: 'sb-refresh-token',
        value: 'new-refresh',
        options: { path: '/', sameSite: 'lax' },
      },
    ];
    options.cookies.setAll(cookiesToSet);

    expect(cookieStore.set).toHaveBeenCalledTimes(2);
    expect(cookieStore.set).toHaveBeenNthCalledWith(
      1,
      'sb-access-token',
      'new-access',
      { path: '/', httpOnly: true }
    );
    expect(cookieStore.set).toHaveBeenNthCalledWith(
      2,
      'sb-refresh-token',
      'new-refresh',
      { path: '/', sameSite: 'lax' }
    );
  });

  it('swallows errors thrown by cookieStore.set in setAll', async () => {
    const cookieStore = {
      getAll: vi.fn().mockReturnValue([]),
      set: vi.fn(() => {
        throw new Error('Cookies can only be modified in a Server Action');
      }),
    };
    const createServerClient = vi.fn();
    const { supabaseServer } = await loadSupabaseServerModule(
      {
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
      },
      { createServerClient, cookieStore }
    );

    await supabaseServer.createSupabaseServerClient();

    const options = createServerClient.mock.calls[0]?.[2] as {
      cookies: {
        setAll: (cookiesToSet: CookieToSet[]) => void;
      };
    };

    expect(() =>
      options.cookies.setAll([
        { name: 'sb-access-token', value: 'new-access', options: {} },
      ])
    ).not.toThrow();
    expect(cookieStore.set).toHaveBeenCalledTimes(1);
  });
});

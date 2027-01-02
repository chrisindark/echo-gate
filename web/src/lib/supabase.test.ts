import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PublicEnv } from './env';

async function loadSupabaseModule(
  publicEnv: PublicEnv,
  createBrowserClient = vi.fn(),
) {
  vi.resetModules();
  vi.doMock('./env', () => ({ publicEnv }));
  vi.doMock('@supabase/ssr', () => ({ createBrowserClient }));
  const supabase = await import('./supabase');
  return { supabase, createBrowserClient };
}

afterEach(() => {
  vi.clearAllMocks();
  vi.resetModules();
  vi.doUnmock('./env');
  vi.doUnmock('@supabase/ssr');
});

describe('isSupabaseConfigured', () => {
  it('is true when URL and publishable key are non-empty after trimming', async () => {
    const { supabase } = await loadSupabaseModule({
      NEXT_PUBLIC_SUPABASE_URL: '  https://xyz.supabase.co  ',
      NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '  sb_publishable_123  ',
    });

    expect(supabase.isSupabaseConfigured).toBe(true);
  });

  it.each([
    [
      'URL is missing',
      { NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123' },
    ],
    [
      'key is missing',
      { NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co' },
    ],
    [
      'URL is blank',
      {
        NEXT_PUBLIC_SUPABASE_URL: '   ',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
      },
    ],
    [
      'key is blank',
      {
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '\t\n ',
      },
    ],
    ['both are missing', {}],
  ])('is false when %s', async (_label, publicEnv) => {
    const { supabase } = await loadSupabaseModule(publicEnv);

    expect(supabase.isSupabaseConfigured).toBe(false);
  });
});

describe('configuredOAuthProviders', () => {
  it('trims, lowercases, and keeps only github and google', async () => {
    const { supabase } = await loadSupabaseModule({
      NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS: ' GitHub , GOOGLE ',
    });

    expect(supabase.configuredOAuthProviders).toEqual(['github', 'google']);
  });

  it('drops empty and unknown entries', async () => {
    const { supabase } = await loadSupabaseModule({
      NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS:
        'github, , gitlab, google, , twitter, ',
    });

    expect(supabase.configuredOAuthProviders).toEqual(['github', 'google']);
  });

  it('yields an empty list when unset', async () => {
    const { supabase } = await loadSupabaseModule({});

    expect(supabase.configuredOAuthProviders).toEqual([]);
  });

  it('yields an empty list when empty', async () => {
    const { supabase } = await loadSupabaseModule({
      NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS: '',
    });

    expect(supabase.configuredOAuthProviders).toEqual([]);
  });
});

describe('getSupabaseClient', () => {
  it('returns null when unconfigured and never creates a browser client', async () => {
    const { supabase, createBrowserClient } = await loadSupabaseModule({});

    expect(supabase.getSupabaseClient()).toBeNull();
    expect(supabase.getSupabaseClient()).toBeNull();
    expect(createBrowserClient).not.toHaveBeenCalled();
  });

  it('returns null without creating a client when only one value is configured', async () => {
    const { supabase, createBrowserClient } = await loadSupabaseModule({
      NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
    });

    expect(supabase.getSupabaseClient()).toBeNull();
    expect(createBrowserClient).not.toHaveBeenCalled();
  });

  it('creates the client once and memoizes the singleton across calls', async () => {
    const sentinel = { marker: 'supabase-client' };
    const createBrowserClient = vi.fn().mockReturnValue(sentinel);
    const { supabase } = await loadSupabaseModule(
      {
        NEXT_PUBLIC_SUPABASE_URL: '  https://xyz.supabase.co  ',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '  sb_publishable_123  ',
      },
      createBrowserClient,
    );

    const first = supabase.getSupabaseClient();
    const second = supabase.getSupabaseClient();
    const third = supabase.getSupabaseClient();

    expect(first).toBe(sentinel);
    expect(second).toBe(first);
    expect(third).toBe(first);
    expect(createBrowserClient).toHaveBeenCalledTimes(1);
    expect(createBrowserClient).toHaveBeenCalledWith(
      'https://xyz.supabase.co',
      'sb_publishable_123',
    );
  });
});

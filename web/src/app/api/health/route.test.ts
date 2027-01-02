import { afterEach, describe, expect, it, vi } from 'vitest';

const PUBLIC_ENV_VARS = [
  'NEXT_PUBLIC_API_BASE_URL',
  'NEXT_PUBLIC_APP_URL',
  'NEXT_PUBLIC_SUPABASE_URL',
  'NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY',
  'NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS',
  'NEXT_PUBLIC_SENTRY_DSN',
  'NEXT_PUBLIC_PRIVACY_EMAIL',
] as const;

async function loadHealth(env: Record<string, string> = {}) {
  for (const key of PUBLIC_ENV_VARS) {
    vi.stubEnv(key, '');
  }
  for (const [key, value] of Object.entries(env)) {
    vi.stubEnv(key, value);
  }
  vi.resetModules();

  const { GET } = await import('./route');
  const response = GET();
  expect(response.status).toBe(200);
  return response.json();
}

describe('/api/health route', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('returns the default health payload', async () => {
    const result = await loadHealth();

    expect(result).toEqual({
      status: 'ok',
      app: 'echo-gate-web',
      supabaseConfigured: false,
      gatewayConfigured: false,
      gatewayUrl: 'http://localhost:8000',
    });
  });

  it('uses NEXT_PUBLIC_API_BASE_URL and strips trailing slashes', async () => {
    const result = await loadHealth({
      NEXT_PUBLIC_API_BASE_URL: 'https://api.example.com/',
    });

    expect(result.gatewayConfigured).toBe(true);
    expect(result.gatewayUrl).toBe('https://api.example.com');
  });

  it('strips multiple trailing slashes from NEXT_PUBLIC_API_BASE_URL', async () => {
    const result = await loadHealth({
      NEXT_PUBLIC_API_BASE_URL: 'https://api.example.com///',
    });

    expect(result.gatewayConfigured).toBe(true);
    expect(result.gatewayUrl).toBe('https://api.example.com');
  });

  it('reports Supabase configured when URL and publishable key are set', async () => {
    const result = await loadHealth({
      NEXT_PUBLIC_SUPABASE_URL: 'https://supabase.example.com',
      NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test',
    });

    expect(result.supabaseConfigured).toBe(true);
  });

  it('reports Supabase not configured when only the URL is set', async () => {
    const result = await loadHealth({
      NEXT_PUBLIC_SUPABASE_URL: 'https://supabase.example.com',
    });

    expect(result.supabaseConfigured).toBe(false);
  });

  it('reports Supabase not configured when only the publishable key is set', async () => {
    const result = await loadHealth({
      NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_test',
    });

    expect(result.supabaseConfigured).toBe(false);
  });

  it('treats empty-string env values as unset without throwing', async () => {
    const result = await loadHealth({
      NEXT_PUBLIC_API_BASE_URL: '',
      NEXT_PUBLIC_SUPABASE_URL: '',
      NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: '',
    });

    expect(result).toEqual({
      status: 'ok',
      app: 'echo-gate-web',
      supabaseConfigured: false,
      gatewayConfigured: false,
      gatewayUrl: 'http://localhost:8000',
    });
  });
});

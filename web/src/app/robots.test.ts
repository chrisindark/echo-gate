import { afterEach, describe, expect, it, vi } from 'vitest';

async function loadRobots() {
  const { default: robots } = await import('./robots');
  return robots();
}

describe('robots', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('falls back to localhost with the default crawl rules', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const result = await loadRobots();

    expect(result).toEqual({
      rules: [
        {
          userAgent: '*',
          allow: ['/', '/login', '/signup', '/forgot-password', '/playground'],
          disallow: ['/admin/', '/quota', '/settings', '/auth/'],
        },
      ],
      sitemap: 'http://localhost:3000/sitemap.xml',
    });
  });

  it('uses NEXT_PUBLIC_APP_URL and strips trailing slashes', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', 'https://app.example.com/');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const result = await loadRobots();

    expect(result.sitemap).toBe('https://app.example.com/sitemap.xml');
  });

  it('strips multiple trailing slashes from NEXT_PUBLIC_APP_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', 'https://app.example.com///');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const result = await loadRobots();

    expect(result.sitemap).toBe('https://app.example.com/sitemap.xml');
  });

  it('falls back to VERCEL_PROJECT_PRODUCTION_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', 'prod.example.com');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const result = await loadRobots();

    expect(result.sitemap).toBe('https://prod.example.com/sitemap.xml');
  });

  it('falls back to VERCEL_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const result = await loadRobots();

    expect(result.sitemap).toBe('https://preview.example.com/sitemap.xml');
  });

  it('prefers NEXT_PUBLIC_APP_URL over Vercel URL env vars', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', 'https://app.example.com');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', 'prod.example.com');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const result = await loadRobots();

    expect(result.sitemap).toBe('https://app.example.com/sitemap.xml');
  });

  it('prefers VERCEL_PROJECT_PRODUCTION_URL over VERCEL_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', 'prod.example.com');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const result = await loadRobots();

    expect(result.sitemap).toBe('https://prod.example.com/sitemap.xml');
  });

  it('ignores whitespace-only Vercel env vars and falls through', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '   ');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const withWhitespaceProd = await loadRobots();
    expect(withWhitespaceProd.sitemap).toBe(
      'https://preview.example.com/sitemap.xml'
    );

    vi.unstubAllEnvs();
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '   ');
    vi.stubEnv('VERCEL_URL', '   ');
    vi.resetModules();

    const withWhitespaceUrl = await loadRobots();
    expect(withWhitespaceUrl.sitemap).toBe('http://localhost:3000/sitemap.xml');
  });
});

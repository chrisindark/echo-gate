import type { MetadataRoute } from 'next';
import { afterEach, describe, expect, it, vi } from 'vitest';

const expectedRoutes = [
  { route: '', changeFrequency: 'weekly', priority: 1 },
  { route: '/playground', changeFrequency: 'monthly', priority: 0.7 },
  { route: '/privacy', changeFrequency: 'monthly', priority: 0.7 },
  { route: '/login', changeFrequency: 'monthly', priority: 0.7 },
  { route: '/signup', changeFrequency: 'monthly', priority: 0.7 },
  { route: '/forgot-password', changeFrequency: 'monthly', priority: 0.7 },
] as const;

function expectSitemapForBaseUrl(
  entries: MetadataRoute.Sitemap,
  baseUrl: string
) {
  expect(entries).toHaveLength(6);
  expect(entries).toEqual(
    expectedRoutes.map(({ route, changeFrequency, priority }) => ({
      url: `${baseUrl}${route}`,
      changeFrequency,
      priority,
    }))
  );
}

async function loadSitemap() {
  const { default: sitemap } = await import('./sitemap');
  return sitemap();
}

describe('sitemap', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('falls back to localhost and lists all routes in order', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'http://localhost:3000');
  });

  it('uses NEXT_PUBLIC_APP_URL and strips trailing slashes', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', 'https://app.example.com/');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'https://app.example.com');
  });

  it('strips multiple trailing slashes from NEXT_PUBLIC_APP_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', 'https://app.example.com///');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'https://app.example.com');
  });

  it('falls back to VERCEL_PROJECT_PRODUCTION_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', 'prod.example.com');
    vi.stubEnv('VERCEL_URL', '');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'https://prod.example.com');
  });

  it('falls back to VERCEL_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'https://preview.example.com');
  });

  it('prefers NEXT_PUBLIC_APP_URL over Vercel URL env vars', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', 'https://app.example.com');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', 'prod.example.com');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'https://app.example.com');
  });

  it('prefers VERCEL_PROJECT_PRODUCTION_URL over VERCEL_URL', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', 'prod.example.com');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const entries = await loadSitemap();

    expectSitemapForBaseUrl(entries, 'https://prod.example.com');
  });

  it('ignores whitespace-only Vercel env vars and falls through', async () => {
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '   ');
    vi.stubEnv('VERCEL_URL', 'preview.example.com');
    vi.resetModules();

    const withWhitespaceProd = await loadSitemap();
    expectSitemapForBaseUrl(withWhitespaceProd, 'https://preview.example.com');

    vi.unstubAllEnvs();
    vi.stubEnv('NEXT_PUBLIC_APP_URL', '');
    vi.stubEnv('VERCEL_PROJECT_PRODUCTION_URL', '   ');
    vi.stubEnv('VERCEL_URL', '   ');
    vi.resetModules();

    const withWhitespaceUrl = await loadSitemap();
    expectSitemapForBaseUrl(withWhitespaceUrl, 'http://localhost:3000');
  });
});

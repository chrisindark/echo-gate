import { NextRequest } from 'next/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { createSupabaseServerClient, exchangeCodeForSession, verifyOtp } =
  vi.hoisted(() => ({
    createSupabaseServerClient: vi.fn(),
    exchangeCodeForSession: vi.fn(),
    verifyOtp: vi.fn(),
  }));

vi.mock('@/lib/supabase-server', () => ({
  createSupabaseServerClient,
}));

import { GET } from './route';

function makeRequest(params: Record<string, string> = {}) {
  const search = new URLSearchParams(params).toString();
  return new NextRequest(
    `http://localhost/auth/callback${search ? `?${search}` : ''}`
  );
}

function getRedirectLocation(response: Response) {
  expect(response.status).toBeGreaterThanOrEqual(300);
  expect(response.status).toBeLessThan(400);
  const location = response.headers.get('location');
  expect(location).not.toBeNull();
  return new URL(location as string);
}

beforeEach(() => {
  vi.clearAllMocks();
  createSupabaseServerClient.mockReset();
  exchangeCodeForSession.mockReset();
  verifyOtp.mockReset();

  createSupabaseServerClient.mockResolvedValue({
    auth: { exchangeCodeForSession, verifyOtp },
  });
  exchangeCodeForSession.mockResolvedValue({ error: null });
  verifyOtp.mockResolvedValue({ error: null });
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('auth callback route GET', () => {
  describe('error parameters', () => {
    it('redirects to /login with error_description without creating a client', async () => {
      const response = await GET(
        makeRequest({ error_description: 'Email link is invalid' })
      );

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/login');
      expect(location.searchParams.get('error')).toBe('Email link is invalid');
      expect(createSupabaseServerClient).not.toHaveBeenCalled();
    });

    it('falls back to the error param when error_description is absent', async () => {
      const response = await GET(makeRequest({ error: 'access_denied' }));

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/login');
      expect(location.searchParams.get('error')).toBe('access_denied');
      expect(createSupabaseServerClient).not.toHaveBeenCalled();
    });
  });

  it('redirects to /login with no error query when the client is null', async () => {
    createSupabaseServerClient.mockResolvedValue(null);

    const response = await GET(makeRequest({ code: 'abc' }));

    const location = getRedirectLocation(response);
    expect(location.origin).toBe('http://localhost');
    expect(location.pathname).toBe('/login');
    expect(location.search).toBe('');
    expect(exchangeCodeForSession).not.toHaveBeenCalled();
    expect(verifyOtp).not.toHaveBeenCalled();
  });

  describe('code path', () => {
    it('redirects to /settings by default on success', async () => {
      const response = await GET(makeRequest({ code: 'abc' }));

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/settings');
      expect(location.search).toBe('');
      expect(exchangeCodeForSession).toHaveBeenCalledWith('abc');
      expect(verifyOtp).not.toHaveBeenCalled();
    });

    it('redirects to the next path on success', async () => {
      const response = await GET(
        makeRequest({ code: 'abc', next: '/orgs' })
      );

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/orgs');
      expect(exchangeCodeForSession).toHaveBeenCalledWith('abc');
    });

    it('redirects to /login with error=bad+code when the exchange fails', async () => {
      exchangeCodeForSession.mockResolvedValue({
        error: { message: 'bad code' },
      });

      const response = await GET(
        makeRequest({ code: 'the-code', next: '/orgs' })
      );

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/login');
      expect(location.search).toBe('?error=bad+code');
      expect(location.searchParams.get('error')).toBe('bad code');
      expect(exchangeCodeForSession).toHaveBeenCalledWith('the-code');
      expect(verifyOtp).not.toHaveBeenCalled();
    });
  });

  describe('token_hash path', () => {
    it('redirects to next on success and passes type and token_hash to verifyOtp', async () => {
      const response = await GET(
        makeRequest({
          token_hash: 'hash-123',
          type: 'magiclink',
          next: '/orgs',
        })
      );

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/orgs');
      expect(verifyOtp).toHaveBeenCalledWith({
        type: 'magiclink',
        token_hash: 'hash-123',
      });
      expect(exchangeCodeForSession).not.toHaveBeenCalled();
    });

    it('redirects to /login with error when verifyOtp fails', async () => {
      verifyOtp.mockResolvedValue({ error: { message: 'expired token' } });

      const response = await GET(
        makeRequest({
          token_hash: 'hash-123',
          type: 'signup',
          next: '/orgs',
        })
      );

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/login');
      expect(location.searchParams.get('error')).toBe('expired token');
      expect(verifyOtp).toHaveBeenCalledWith({
        type: 'signup',
        token_hash: 'hash-123',
      });
      expect(exchangeCodeForSession).not.toHaveBeenCalled();
    });
  });

  describe('no code or token_hash', () => {
    it('redirects to the sanitized next path without calling auth methods', async () => {
      const response = await GET(makeRequest({ next: '/orgs' }));

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/orgs');
      expect(exchangeCodeForSession).not.toHaveBeenCalled();
      expect(verifyOtp).not.toHaveBeenCalled();
    });
  });

  describe('open-redirect sanitization of next', () => {
    it.each([
      '//evil.com',
      '/\\evil.com',
      'https://evil.com',
      '/settings\r',
      '/settings\n',
      '',
    ])('normalizes next=%j to /settings on the request origin', async (next) => {
      const response = await GET(makeRequest({ code: 'abc', next }));

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/settings');
      expect(location.search).toBe('');
    });

    it('normalizes a missing next value to /settings', async () => {
      const response = await GET(makeRequest({ code: 'abc' }));

      const location = getRedirectLocation(response);
      expect(location.origin).toBe('http://localhost');
      expect(location.pathname).toBe('/settings');
      expect(location.search).toBe('');
    });

    it.each([
      ['/orgs', '/orgs', ''],
      ['/settings?tab=keys', '/settings', '?tab=keys'],
    ])(
      'preserves the normal next path %s on the request origin',
      async (next, expectedPathname, expectedSearch) => {
        const response = await GET(makeRequest({ code: 'abc', next }));

        const location = getRedirectLocation(response);
        expect(location.origin).toBe('http://localhost');
        expect(location.pathname).toBe(expectedPathname);
        expect(location.search).toBe(expectedSearch);
      }
    );
  });
});

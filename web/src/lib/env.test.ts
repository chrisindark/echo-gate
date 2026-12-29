import { describe, expect, it } from 'vitest';
import { parsePublicEnv } from './env';

describe('parsePublicEnv', () => {
  it('accepts unset optional variables', () => {
    expect(parsePublicEnv({})).toEqual({});
  });

  it('accepts valid public URLs and keys', () => {
    expect(
      parsePublicEnv({
        NEXT_PUBLIC_API_BASE_URL: 'https://api.example.com',
        NEXT_PUBLIC_APP_URL: 'https://app.example.com',
        NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
        NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
        NEXT_PUBLIC_SENTRY_DSN: 'https://key@o1.ingest.sentry.io/1',
      })
    ).toEqual({
      NEXT_PUBLIC_API_BASE_URL: 'https://api.example.com',
      NEXT_PUBLIC_APP_URL: 'https://app.example.com',
      NEXT_PUBLIC_SUPABASE_URL: 'https://xyz.supabase.co',
      NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_123',
      NEXT_PUBLIC_SENTRY_DSN: 'https://key@o1.ingest.sentry.io/1',
    });
  });

  it('rejects a malformed URL', () => {
    expect(() =>
      parsePublicEnv({ NEXT_PUBLIC_API_BASE_URL: 'not-a-url' })
    ).toThrow(/Invalid public environment configuration/);
  });
});

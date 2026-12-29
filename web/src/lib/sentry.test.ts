import { describe, expect, it } from 'vitest';
import { scrubSentryEvent } from './sentry';

describe('scrubSentryEvent', () => {
  it('removes identities, request secrets, tags, exception values, and breadcrumb secrets', () => {
    const event = {
      user: { email: 'owner@example.com' },
      request: {
        url: 'https://app.example.com/traces?token=secret#frag',
        headers: { Authorization: 'Bearer abc' },
        cookies: 'session=secret',
        data: { password: 'secret' },
      },
      tags: { tenant: 'acme', authToken: 'hidden' },
      message: 'failed Bearer top-secret',
      exception: { values: [{ value: 'postgres://u:dbpass@db/x' }] },
      breadcrumbs: [
        { message: 'fetch Bearer crumb-secret', data: { api_key: 'key' } },
      ],
      extra: { note: 'Bearer extra', nested: { token: 'nested-secret' } },
    } as unknown as Parameters<typeof scrubSentryEvent>[0];

    const scrubbed = scrubSentryEvent(event);
    const json = JSON.stringify(scrubbed);
    expect(json).not.toContain('secret');
    expect(json).not.toContain('hidden');
    expect(json).not.toContain('dbpass');
    expect(json).not.toContain('crumb-secret');
    expect(json).not.toContain('nested-secret');
    expect(scrubbed.request?.url).toBe('https://app.example.com/traces');
  });
});

import { describe, expect, it } from 'vitest';
import { buildAuthHeaders } from './providers';

describe('buildAuthHeaders', () => {
  it('prefers Bearer JWT + X-Organization-ID when signed in with an active org', () => {
    expect(buildAuthHeaders('eg_personal_key', 'jwt_token', 42)).toEqual({
      Authorization: 'Bearer jwt_token',
      'X-Organization-ID': '42',
    });
  });

  it('uses X-API-Key over Bearer when no organization is selected', () => {
    expect(buildAuthHeaders('eg_key', 'jwt_token', null)).toEqual({
      'X-API-Key': 'eg_key',
    });
  });

  it('falls back to Bearer JWT in personal mode when no API key is configured', () => {
    expect(buildAuthHeaders('', 'jwt_token', null)).toEqual({
      Authorization: 'Bearer jwt_token',
    });
  });

  it('ignores organizationId when not signed in', () => {
    expect(buildAuthHeaders('eg_key', null, 42)).toEqual({
      'X-API-Key': 'eg_key',
    });
    expect(buildAuthHeaders(null, null, 42)).toEqual({});
  });
});

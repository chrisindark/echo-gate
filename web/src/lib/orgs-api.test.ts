import { describe, expect, it } from 'vitest';
import {
  canGrantOrgScopes,
  hasOrgScope,
  validateOrgSlug,
} from './orgs-api';

describe('hasOrgScope', () => {
  it('grants any scope when org:* wildcard is present', () => {
    expect(hasOrgScope(['org:*'], 'members:write')).toBe(true);
    expect(hasOrgScope(['org:*'], 'byok:read')).toBe(true);
  });

  it('satisfies read scopes when matching write scope is granted', () => {
    expect(hasOrgScope(['keys:write'], 'keys:read')).toBe(true);
    expect(hasOrgScope(['gateway:write'], 'gateway:read')).toBe(true);
    expect(hasOrgScope(['keys:read'], 'keys:write')).toBe(false);
  });

  it('returns false when scopes are missing or empty', () => {
    expect(hasOrgScope([], 'org:read')).toBe(false);
    expect(hasOrgScope(null, 'org:read')).toBe(false);
  });
});

describe('canGrantOrgScopes', () => {
  it('allows granting subsets covered by actor scopes', () => {
    expect(
      canGrantOrgScopes(['keys:write', 'usage:read'], ['keys:read', 'usage:read'])
    ).toBe(true);
    expect(
      canGrantOrgScopes(['keys:read'], ['keys:write'])
    ).toBe(false);
  });
});

describe('validateOrgSlug', () => {
  it('accepts blank or valid slugs', () => {
    expect(validateOrgSlug('')).toBeNull();
    expect(validateOrgSlug('   ')).toBeNull();
    expect(validateOrgSlug('acme-ai-1')).toBeNull();
    expect(validateOrgSlug('a')).toBeNull();
  });

  it('rejects invalid formats and all-digit slugs', () => {
    expect(validateOrgSlug('-acme')).not.toBeNull();
    expect(validateOrgSlug('acme_ai')).not.toBeNull();
    expect(validateOrgSlug('12345')).not.toBeNull();
  });
});

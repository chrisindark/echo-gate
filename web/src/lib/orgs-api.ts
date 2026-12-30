import { API_ROOT } from '@/lib/api';
import { createHttpClient } from '@/lib/http-client';
import { unwrapApiResponse } from '@/lib/user-api';

export type MemberStatus = 'active' | 'invited' | 'suspended';

export interface Organization {
  id: number;
  tenant_id: string;
  name: string;
  slug?: string | null;
  created_by_user_id: string;
  created_at: string;
  updated_at: string;
}

export interface OrganizationWithMembership extends Organization {
  scopes: string[];
  status: MemberStatus | string;
}

export interface OrganizationCreate {
  name: string;
  slug?: string | null;
}

export interface OrganizationUpdate {
  name?: string | null;
  slug?: string | null;
}

export interface OrganizationMember {
  id: number;
  org_id: number;
  user_id: string;
  email?: string | null;
  scopes: string[];
  status: MemberStatus | string;
  invited_by_user_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface OrganizationMemberCreate {
  user_id: string;
  email?: string | null;
  scopes: string[];
  status?: MemberStatus;
}

export interface OrganizationMemberUpdate {
  scopes?: string[] | null;
  status?: MemberStatus | null;
}

export const ORG_WILDCARD_SCOPE = 'org:*';

export const DEFAULT_ORG_SCOPES: readonly string[] = [
  'org:*',
  'byok:read',
  'byok:write',
  'cache:read',
  'gateway:read',
  'gateway:write',
  'keys:read',
  'keys:write',
  'members:read',
  'members:write',
  'org:read',
  'org:write',
  'policy:read',
  'policy:write',
  'quota:read',
  'usage:read',
];

export const ORG_SCOPE_PRESETS: ReadonlyArray<{
  id: string;
  label: string;
  description: string;
  scopes: string[];
}> = [
  {
    id: 'admin',
    label: 'Owner / Admin',
    description: 'Full access to organisation settings, members, keys, and traffic',
    scopes: ['org:*'],
  },
  {
    id: 'developer',
    label: 'Developer',
    description: 'Run gateway traffic, manage API keys & BYOK credentials, view traces',
    scopes: [
      'org:read',
      'gateway:write',
      'keys:write',
      'byok:write',
      'cache:read',
      'quota:read',
      'usage:read',
    ],
  },
  {
    id: 'viewer',
    label: 'Read-only Viewer',
    description: 'View organisation details, keys, analytics, and traces without mutating',
    scopes: ['org:read', 'gateway:read', 'keys:read', 'usage:read', 'quota:read'],
  },
];

const SLUG_RE = /^[a-z0-9](?:[a-z0-9-]{0,118}[a-z0-9])?$/;

export function validateOrgSlug(rawSlug: string): string | null {
  const normalized = rawSlug.trim().toLowerCase();
  if (!normalized) return null;
  if (!SLUG_RE.test(normalized)) {
    return 'Slug must use lowercase letters, numbers, and hyphens, starting and ending with a letter or number.';
  }
  if (/^\d+$/.test(normalized)) {
    return 'Slug cannot be all digits.';
  }
  return null;
}

/**
 * Mirror backend ``scopes_include``: ``org:*`` satisfies any scope, and
 * ``<resource>:write`` satisfies ``<resource>:read``.
 */
export function hasOrgScope(
  granted: ReadonlyArray<string> | ReadonlySet<string> | null | undefined,
  requiredScope: string
): boolean {
  if (!granted) return false;
  const set = granted instanceof Set ? granted : new Set(granted);
  if (set.has(ORG_WILDCARD_SCOPE) || set.has(requiredScope)) {
    return true;
  }
  const sepIdx = requiredScope.indexOf(':');
  if (sepIdx !== -1 && requiredScope.slice(sepIdx + 1) === 'read') {
    const resource = requiredScope.slice(0, sepIdx);
    if (set.has(`${resource}:write`)) {
      return true;
    }
  }
  return false;
}

export function canGrantOrgScopes(
  actorScopes: ReadonlyArray<string> | ReadonlySet<string> | null | undefined,
  targetScopes: ReadonlyArray<string>
): boolean {
  return targetScopes.every((scope) => hasOrgScope(actorScopes, scope));
}

// /api/v1/orgs* endpoints never send X-Organization-ID so listing, creating,
// or accepting invitations keeps working even if a stored workspace is stale.
function orgsClient(token: string) {
  return createHttpClient({
    prefix: API_ROOT,
    throwHttpErrors: false,
    getToken: () => token,
  });
}

export async function listOrgScopes(token: string): Promise<string[]> {
  const res = await orgsClient(token).get('api/v1/orgs/scopes');
  return unwrapApiResponse<string[]>(res);
}

export async function listMyOrganizations(
  token: string,
  includeInactive = false
): Promise<OrganizationWithMembership[]> {
  const res = await orgsClient(token).get(
    `api/v1/orgs?include_inactive=${includeInactive ? 'true' : 'false'}`
  );
  return unwrapApiResponse<OrganizationWithMembership[]>(res);
}

export async function createOrganization(
  token: string,
  data: OrganizationCreate
): Promise<OrganizationWithMembership> {
  const payload: OrganizationCreate = {
    name: data.name.trim(),
    ...(data.slug !== undefined
      ? { slug: data.slug ? data.slug.trim().toLowerCase() : null }
      : {}),
  };
  const res = await orgsClient(token).post('api/v1/orgs', { json: payload });
  return unwrapApiResponse<OrganizationWithMembership>(res);
}

export async function getOrganization(
  token: string,
  orgId: number
): Promise<OrganizationWithMembership> {
  const res = await orgsClient(token).get(`api/v1/orgs/${orgId}`);
  return unwrapApiResponse<OrganizationWithMembership>(res);
}

export async function updateOrganization(
  token: string,
  orgId: number,
  data: OrganizationUpdate
): Promise<Organization> {
  const res = await orgsClient(token).patch(`api/v1/orgs/${orgId}`, {
    json: data,
  });
  return unwrapApiResponse<Organization>(res);
}

export async function deleteOrganization(
  token: string,
  orgId: number
): Promise<void> {
  const res = await orgsClient(token).delete(`api/v1/orgs/${orgId}`);
  await unwrapApiResponse<null>(res);
}

export async function listOrgMembers(
  token: string,
  orgId: number
): Promise<OrganizationMember[]> {
  const res = await orgsClient(token).get(`api/v1/orgs/${orgId}/members`);
  return unwrapApiResponse<OrganizationMember[]>(res);
}

export async function addOrgMember(
  token: string,
  orgId: number,
  data: OrganizationMemberCreate
): Promise<OrganizationMember> {
  const res = await orgsClient(token).post(`api/v1/orgs/${orgId}/members`, {
    json: data,
  });
  return unwrapApiResponse<OrganizationMember>(res);
}

export async function updateOrgMember(
  token: string,
  orgId: number,
  memberId: number,
  data: OrganizationMemberUpdate
): Promise<OrganizationMember> {
  const res = await orgsClient(token).patch(
    `api/v1/orgs/${orgId}/members/${memberId}`,
    { json: data }
  );
  return unwrapApiResponse<OrganizationMember>(res);
}

export async function removeOrgMember(
  token: string,
  orgId: number,
  memberId: number
): Promise<void> {
  const res = await orgsClient(token).delete(
    `api/v1/orgs/${orgId}/members/${memberId}`
  );
  await unwrapApiResponse<null>(res);
}

export async function acceptOrgInvitation(
  token: string,
  orgId: number
): Promise<OrganizationMember> {
  const res = await orgsClient(token).post(`api/v1/orgs/${orgId}/accept`);
  return unwrapApiResponse<OrganizationMember>(res);
}

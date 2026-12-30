import { API_ROOT, errorMessageFrom } from '@/lib/api';
import { createHttpClient } from '@/lib/http-client';

export interface UserProfile {
  user_id: string;
  tenant_id: string;
  email?: string | null;
  role?: string | null;
}

export interface ApiKeyItem {
  id: number;
  name: string;
  key_prefix: string;
  tenant_id: string;
  user_id?: string | null;
  is_active: boolean;
  expires_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApiKeyCreated extends ApiKeyItem {
  api_key: string;
}

export interface ApiKeyRotated {
  new_key: ApiKeyCreated;
  expiring_key: ApiKeyItem;
}

/** Metadata only — the secret is never returned by the gateway. */
export interface ProviderCredentialResponse {
  id: number;
  tenant_id: string;
  provider: string;
  label: string;
  key_suffix: string;
  fingerprint: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface ProviderCredentialCreate {
  provider: string;
  label: string;
  api_key: string;
}

interface ApiResponse<T> {
  success: boolean;
  response: T;
  error?: string | null;
}

export async function unwrapApiResponse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let message = `Request failed with status ${res.status}`;
    try {
      const data = await res.json();
      message = errorMessageFrom(data, message);
    } catch {
      // ignore
    }
    throw new Error(message);
  }
  const body = (await res.json()) as ApiResponse<T>;
  return body.response;
}

function normalizeOrgHeader(
  organizationId?: number | string | null
): Record<string, string> | undefined {
  if (organizationId === null || organizationId === undefined) {
    return undefined;
  }
  const trimmed = String(organizationId).trim();
  return trimmed ? { 'X-Organization-ID': trimmed } : undefined;
}

function userClient(
  token: string,
  organizationId?: number | string | null
) {
  return createHttpClient({
    prefix: API_ROOT,
    throwHttpErrors: false,
    headers: normalizeOrgHeader(organizationId),
    getToken: () => token,
  });
}

export async function getUserProfile(
  token: string,
  organizationId?: number | string | null
): Promise<UserProfile> {
  const res = await userClient(token, organizationId).get('api/v1/user/me');
  return unwrapApiResponse<UserProfile>(res);
}

export async function listUserApiKeys(
  token: string,
  skip = 0,
  limit = 100,
  organizationId?: number | string | null
): Promise<ApiKeyItem[]> {
  const res = await userClient(token, organizationId).get(
    `api/v1/user/api-keys?skip=${skip}&limit=${limit}`
  );
  return unwrapApiResponse<ApiKeyItem[]>(res);
}

export async function createUserApiKey(
  token: string,
  name: string,
  organizationId?: number | string | null
): Promise<ApiKeyCreated> {
  const res = await userClient(token, organizationId).post(
    'api/v1/user/api-keys',
    {
      json: { name },
    }
  );
  return unwrapApiResponse<ApiKeyCreated>(res);
}

export async function revokeUserApiKey(
  token: string,
  keyId: number,
  organizationId?: number | string | null
): Promise<void> {
  const res = await userClient(token, organizationId).delete(
    `api/v1/user/api-keys/${keyId}`
  );
  await unwrapApiResponse<null>(res);
}

export async function rotateUserApiKey(
  token: string,
  keyId: number,
  graceHours = 24,
  organizationId?: number | string | null
): Promise<ApiKeyRotated> {
  const res = await userClient(token, organizationId).post(
    `api/v1/user/api-keys/${keyId}/rotate`,
    { json: { grace_hours: graceHours } }
  );
  return unwrapApiResponse<ApiKeyRotated>(res);
}

export async function listProviderCredentials(
  token: string,
  organizationId?: number | string | null
): Promise<ProviderCredentialResponse[]> {
  const res = await userClient(token, organizationId).get(
    'api/v1/user/provider-credentials'
  );
  return unwrapApiResponse<ProviderCredentialResponse[]>(res);
}

export async function createProviderCredential(
  token: string,
  data: ProviderCredentialCreate,
  organizationId?: number | string | null
): Promise<ProviderCredentialResponse> {
  const res = await userClient(token, organizationId).post(
    'api/v1/user/provider-credentials',
    {
      json: data,
    }
  );
  return unwrapApiResponse<ProviderCredentialResponse>(res);
}

export async function revokeProviderCredential(
  token: string,
  credentialId: number,
  organizationId?: number | string | null
): Promise<void> {
  const res = await userClient(token, organizationId).delete(
    `api/v1/user/provider-credentials/${credentialId}`
  );
  await unwrapApiResponse<null>(res);
}

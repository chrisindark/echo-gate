'use client';
import { publicEnv } from '@/lib/env';
import {
  createOrganization,
  listMyOrganizations,
  OrganizationWithMembership,
} from '@/lib/orgs-api';
import {
  configuredOAuthProviders,
  getSupabaseClient,
  isSupabaseConfigured,
} from '@/lib/supabase';
import { getUserProfile, UserProfile } from '@/lib/user-api';
import type { Session, User } from '@supabase/supabase-js';
import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

const ACTIVE_ORG_STORAGE = 'echo_gate_active_org_id';
const PENDING_ORG_STORAGE = 'echo_gate_pending_org';
const PENDING_ORG_TTL_MS = 30 * 60 * 1000;

interface PendingOrgIntent {
  name: string;
  email?: string;
  nonce?: string;
  createdAt: number;
}

interface SignUpResult {
  error: Error | null;
  needsEmailConfirmation: boolean;
}

interface AuthContextType {
  user: User | null;
  session: Session | null;
  accessToken: string | null;
  tenantId: string | null;
  profile: UserProfile | null;
  organizations: OrganizationWithMembership[];
  pendingInvitations: OrganizationWithMembership[];
  activeOrganizationId: number | null;
  activeOrganization: OrganizationWithMembership | null;
  orgsLoading: boolean;
  orgsError: string | null;
  pendingOrgProvisionError: string | null;
  dismissPendingOrgError: () => void;
  setActiveOrganizationId: (orgId: number | null) => void;
  refreshOrganizations: () => Promise<OrganizationWithMembership[]>;
  isLoading: boolean;
  isConfigured: boolean;
  oauthProviders: ('github' | 'google')[];
  signInWithEmail: (
    email: string,
    password: string
  ) => Promise<{ error: Error | null }>;
  signUpWithEmail: (
    email: string,
    password: string,
    fullName?: string,
    organizationName?: string
  ) => Promise<SignUpResult>;
  signInWithOAuth: (
    provider: 'github' | 'google',
    nextPath?: string,
    organizationName?: string
  ) => Promise<{ error: Error | null }>;
  resendSignupConfirmation: (email: string) => Promise<{ error: Error | null }>;
  resetPasswordForEmail: (email: string) => Promise<{ error: Error | null }>;
  updatePassword: (password: string) => Promise<{ error: Error | null }>;
  signOut: () => Promise<void>;
  refreshProfile: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

function getOrigin(): string {
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin;
  }
  return publicEnv.NEXT_PUBLIC_APP_URL?.replace(/\/+$/, '') || '';
}

function readStoredOrgId(): number | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = localStorage.getItem(ACTIVE_ORG_STORAGE);
    if (!raw) return null;
    const parsed = Number.parseInt(raw, 10);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  } catch {
    return null;
  }
}

function writeStoredOrgId(orgId: number | null): void {
  if (typeof window === 'undefined') return;
  try {
    if (orgId === null) {
      localStorage.removeItem(ACTIVE_ORG_STORAGE);
    } else {
      localStorage.setItem(ACTIVE_ORG_STORAGE, String(orgId));
    }
  } catch {
    // ignore storage errors
  }
}

function generateNonce(): string {
  if (
    typeof crypto !== 'undefined' &&
    typeof crypto.randomUUID === 'function'
  ) {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function appendQueryParam(path: string, key: string, value: string): string {
  const [base, hash] = path.split('#', 2);
  const separator = base.includes('?') ? '&' : '?';
  const withParam = `${base}${separator}${encodeURIComponent(key)}=${encodeURIComponent(value)}`;
  return hash ? `${withParam}#${hash}` : withParam;
}

function readOnboardToken(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return new URLSearchParams(window.location.search).get('org_onboard');
  } catch {
    return null;
  }
}

function clearOnboardTokenFromUrl(): void {
  if (typeof window === 'undefined') return;
  try {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('org_onboard')) return;
    url.searchParams.delete('org_onboard');
    window.history.replaceState(
      {},
      '',
      `${url.pathname}${url.search}${url.hash}`
    );
  } catch {
    // ignore history errors
  }
}

function savePendingOrgIntent(
  name: string,
  email?: string,
  nonce?: string
): void {
  if (typeof window === 'undefined') return;
  const trimmed = name.trim();
  if (!trimmed) return;
  try {
    const payload: PendingOrgIntent = {
      name: trimmed,
      ...(email?.trim() ? { email: email.trim().toLowerCase() } : {}),
      ...(nonce ? { nonce } : {}),
      createdAt: Date.now(),
    };
    localStorage.setItem(PENDING_ORG_STORAGE, JSON.stringify(payload));
  } catch {
    // ignore
  }
}

function clearPendingOrgIntent(): void {
  if (typeof window === 'undefined') return;
  try {
    localStorage.removeItem(PENDING_ORG_STORAGE);
  } catch {
    // ignore
  }
}

function consumePendingOrgIntent(
  userEmail?: string | null,
  onboardToken?: string | null
): string | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = localStorage.getItem(PENDING_ORG_STORAGE);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PendingOrgIntent>;
    if (
      !parsed ||
      typeof parsed.name !== 'string' ||
      !parsed.name.trim() ||
      typeof parsed.createdAt !== 'number' ||
      Date.now() - parsed.createdAt > PENDING_ORG_TTL_MS
    ) {
      localStorage.removeItem(PENDING_ORG_STORAGE);
      return null;
    }
    const storedEmail =
      typeof parsed.email === 'string' ? parsed.email.trim().toLowerCase() : '';
    if (storedEmail) {
      // Email signup: only the account that initiated signup may claim the org.
      if (!userEmail || storedEmail !== userEmail.trim().toLowerCase()) {
        return null;
      }
    } else {
      // OAuth signup cannot know the email beforehand, so require the one-time
      // nonce carried through the callback URL.
      const storedNonce = typeof parsed.nonce === 'string' ? parsed.nonce : '';
      if (!storedNonce || !onboardToken || storedNonce !== onboardToken) {
        return null;
      }
    }
    localStorage.removeItem(PENDING_ORG_STORAGE);
    return parsed.name.trim();
  } catch {
    clearPendingOrgIntent();
    return null;
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [allMemberships, setAllMemberships] = useState<
    OrganizationWithMembership[]
  >([]);
  const [activeOrganizationId, setActiveOrganizationIdState] = useState<
    number | null
  >(() => readStoredOrgId());
  const [orgsLoading, setOrgsLoading] = useState<boolean>(false);
  const [orgsError, setOrgsError] = useState<string | null>(null);
  const [pendingOrgProvisionError, setPendingOrgProvisionError] = useState<
    string | null
  >(null);
  const [isLoading, setIsLoading] = useState<boolean>(
    () => isSupabaseConfigured
  );

  const activeOrgIdRef = useRef<number | null>(activeOrganizationId);
  const membershipsRef = useRef<OrganizationWithMembership[]>([]);
  const syncChainRef = useRef<Promise<OrganizationWithMembership[]>>(
    Promise.resolve([])
  );

  useEffect(() => {
    activeOrgIdRef.current = activeOrganizationId;
  }, [activeOrganizationId]);

  const supabase = getSupabaseClient();

  const organizations = useMemo(
    () => allMemberships.filter((org) => org.status === 'active'),
    [allMemberships]
  );

  const pendingInvitations = useMemo(
    () => allMemberships.filter((org) => org.status === 'invited'),
    [allMemberships]
  );

  const activeOrganization = useMemo(
    () =>
      activeOrganizationId !== null
        ? (organizations.find((org) => org.id === activeOrganizationId) ?? null)
        : null,
    [organizations, activeOrganizationId]
  );

  const fetchProfileForWorkspace = useCallback(
    async (token: string, orgId: number | null) => {
      try {
        const p = await getUserProfile(token, orgId);
        setProfile(p);
      } catch {
        // Backend may be offline or unconfigured; fallback to user metadata or id
        setProfile(null);
      }
    },
    []
  );

  const syncWorkspaceForSession = useCallback(
    (
      token: string,
      userEmail?: string | null,
      preferredOrgId?: number | null
    ): Promise<OrganizationWithMembership[]> => {
      const run = async (): Promise<OrganizationWithMembership[]> => {
        setOrgsLoading(true);
        setOrgsError(null);

        let nextPreferredOrgId = preferredOrgId;
        const onboardToken = readOnboardToken();
        if (onboardToken) {
          clearOnboardTokenFromUrl();
        }
        const pendingName = consumePendingOrgIntent(userEmail, onboardToken);
        if (pendingName) {
          try {
            const created = await createOrganization(token, {
              name: pendingName,
            });
            nextPreferredOrgId = created.id;
            setPendingOrgProvisionError(null);
          } catch (err: unknown) {
            setPendingOrgProvisionError(
              err instanceof Error
                ? `Account created, but creating organization "${pendingName}" failed: ${err.message}`
                : `Account created, but creating organization "${pendingName}" failed.`
            );
          }
        }

        let memberships: OrganizationWithMembership[] = [];
        try {
          memberships = await listMyOrganizations(token, true);
          membershipsRef.current = memberships;
          setAllMemberships(memberships);
        } catch (err: unknown) {
          setOrgsError(
            err instanceof Error ? err.message : 'Failed to load organizations.'
          );
          await fetchProfileForWorkspace(token, null);
          return [];
        } finally {
          setOrgsLoading(false);
        }

        const activeOrgs = memberships.filter((m) => m.status === 'active');
        const candidateOrgId =
          nextPreferredOrgId !== undefined
            ? nextPreferredOrgId
            : activeOrgIdRef.current;

        const validOrgId =
          candidateOrgId !== null &&
          activeOrgs.some((org) => org.id === candidateOrgId)
            ? candidateOrgId
            : null;

        activeOrgIdRef.current = validOrgId;
        setActiveOrganizationIdState(validOrgId);
        writeStoredOrgId(validOrgId);

        await fetchProfileForWorkspace(token, validOrgId);
        return memberships;
      };

      const chained = syncChainRef.current.then(run, run);
      syncChainRef.current = chained.catch(() => []);
      return chained;
    },
    [fetchProfileForWorkspace]
  );

  useEffect(() => {
    if (!supabase) {
      return;
    }

    let isMounted = true;

    supabase.auth
      .getSession()
      .then(({ data: { session: initialSession } }) => {
        if (!isMounted) return;
        setSession(initialSession);
        setUser(initialSession?.user ?? null);
        if (initialSession?.access_token) {
          syncWorkspaceForSession(
            initialSession.access_token,
            initialSession.user?.email
          ).finally(() => {
            if (isMounted) setIsLoading(false);
          });
        } else {
          membershipsRef.current = [];
          setAllMemberships([]);
          setProfile(null);
          setIsLoading(false);
        }
      })
      .catch(() => {
        if (isMounted) setIsLoading(false);
      });

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, currentSession) => {
      setSession(currentSession);
      setUser(currentSession?.user ?? null);
      if (currentSession?.access_token) {
        void syncWorkspaceForSession(
          currentSession.access_token,
          currentSession.user?.email
        ).finally(() => {
          if (isMounted) setIsLoading(false);
        });
      } else {
        membershipsRef.current = [];
        setProfile(null);
        setAllMemberships([]);
        setOrgsError(null);
        setIsLoading(false);
      }
    });

    return () => {
      isMounted = false;
      subscription.unsubscribe();
    };
  }, [supabase, syncWorkspaceForSession]);

  const accessToken = session?.access_token ?? null;
  const userEmail = session?.user?.email ?? null;

  const setActiveOrganizationId = useCallback(
    (orgId: number | null) => {
      const valid =
        orgId === null ||
        membershipsRef.current.some(
          (org) => org.id === orgId && org.status === 'active'
        );
      const next = valid ? orgId : null;
      activeOrgIdRef.current = next;
      setActiveOrganizationIdState(next);
      writeStoredOrgId(next);
      if (accessToken) {
        void fetchProfileForWorkspace(accessToken, next);
      }
    },
    [accessToken, fetchProfileForWorkspace]
  );

  const refreshOrganizations = useCallback(async () => {
    if (!accessToken) {
      membershipsRef.current = [];
      setAllMemberships([]);
      return [];
    }
    return syncWorkspaceForSession(accessToken, userEmail);
  }, [accessToken, userEmail, syncWorkspaceForSession]);

  const signInWithEmail = async (email: string, password: string) => {
    if (!supabase) {
      return { error: new Error('Supabase is not configured.') };
    }
    const { data, error } = await supabase.auth.signInWithPassword({
      email,
      password,
    });
    if (error) {
      return { error: new Error(error.message) };
    }
    if (data.session?.access_token) {
      await syncWorkspaceForSession(
        data.session.access_token,
        data.session.user?.email ?? email
      );
    }
    return { error: null };
  };

  const signUpWithEmail = async (
    email: string,
    password: string,
    fullName?: string,
    organizationName?: string
  ): Promise<SignUpResult> => {
    if (!supabase) {
      return {
        error: new Error('Supabase is not configured.'),
        needsEmailConfirmation: false,
      };
    }
    const orgName = organizationName?.trim() || '';
    if (orgName) {
      savePendingOrgIntent(orgName, email);
    }
    const origin = getOrigin();
    const { data, error } = await supabase.auth.signUp({
      email,
      password,
      options: {
        emailRedirectTo: origin
          ? `${origin}/auth/callback?next=${encodeURIComponent(orgName ? '/orgs' : '/settings')}`
          : undefined,
        data: fullName?.trim() ? { full_name: fullName.trim() } : undefined,
      },
    });
    if (error) {
      if (orgName) clearPendingOrgIntent();
      return { error: new Error(error.message), needsEmailConfirmation: false };
    }
    if (data.session?.access_token) {
      await syncWorkspaceForSession(
        data.session.access_token,
        data.user?.email ?? email
      );
    }
    return {
      error: null,
      needsEmailConfirmation: Boolean(data.user && !data.session),
    };
  };

  const signInWithOAuth = async (
    provider: 'github' | 'google',
    nextPath = '/settings',
    organizationName?: string
  ) => {
    if (!supabase) {
      return { error: new Error('Supabase is not configured.') };
    }
    const orgName = organizationName?.trim() || '';
    let onboardNonce: string | undefined;
    if (orgName) {
      onboardNonce = generateNonce();
      savePendingOrgIntent(orgName, undefined, onboardNonce);
    }
    const origin = getOrigin();
    const safeNext =
      nextPath.startsWith('/') &&
      !nextPath.startsWith('//') &&
      !nextPath.startsWith('/\\') &&
      !nextPath.includes('\r') &&
      !nextPath.includes('\n')
        ? nextPath
        : '/settings';
    const redirectNext = onboardNonce
      ? appendQueryParam(safeNext, 'org_onboard', onboardNonce)
      : safeNext;
    const { error } = await supabase.auth.signInWithOAuth({
      provider,
      options: {
        redirectTo: origin
          ? `${origin}/auth/callback?next=${encodeURIComponent(redirectNext)}`
          : undefined,
      },
    });
    if (error && orgName) {
      clearPendingOrgIntent();
    }
    return { error: error ? new Error(error.message) : null };
  };

  const resendSignupConfirmation = async (email: string) => {
    if (!supabase) {
      return { error: new Error('Supabase is not configured.') };
    }
    const origin = getOrigin();
    const { error } = await supabase.auth.resend({
      type: 'signup',
      email,
      options: {
        emailRedirectTo: origin
          ? `${origin}/auth/callback?next=/settings`
          : undefined,
      },
    });
    return { error: error ? new Error(error.message) : null };
  };

  const resetPasswordForEmail = async (email: string) => {
    if (!supabase) {
      return { error: new Error('Supabase is not configured.') };
    }
    const origin = getOrigin();
    const { error } = await supabase.auth.resetPasswordForEmail(email, {
      redirectTo: origin
        ? `${origin}/auth/callback?next=/reset-password`
        : undefined,
    });
    return { error: error ? new Error(error.message) : null };
  };

  const updatePassword = async (password: string) => {
    if (!supabase) {
      return { error: new Error('Supabase is not configured.') };
    }
    const { error } = await supabase.auth.updateUser({ password });
    return { error: error ? new Error(error.message) : null };
  };

  const signOut = async () => {
    if (supabase) {
      await supabase.auth.signOut();
    }
    clearPendingOrgIntent();
    writeStoredOrgId(null);
    activeOrgIdRef.current = null;
    membershipsRef.current = [];
    setUser(null);
    setSession(null);
    setProfile(null);
    setAllMemberships([]);
    setActiveOrganizationIdState(null);
    setOrgsError(null);
    setPendingOrgProvisionError(null);
  };

  const refreshProfile = async () => {
    if (session?.access_token) {
      await fetchProfileForWorkspace(
        session.access_token,
        activeOrgIdRef.current
      );
    }
  };

  const tenantId =
    activeOrganization?.tenant_id ||
    profile?.tenant_id ||
    (user?.id ? `usr_${user.id}` : null);

  return (
    <AuthContext.Provider
      value={{
        user,
        session,
        accessToken: session?.access_token ?? null,
        tenantId,
        profile,
        organizations,
        pendingInvitations,
        activeOrganizationId: activeOrganization?.id ?? null,
        activeOrganization,
        orgsLoading,
        orgsError,
        pendingOrgProvisionError,
        dismissPendingOrgError: () => setPendingOrgProvisionError(null),
        setActiveOrganizationId,
        refreshOrganizations,
        isLoading,
        isConfigured: isSupabaseConfigured,
        oauthProviders: configuredOAuthProviders,
        signInWithEmail,
        signUpWithEmail,
        signInWithOAuth,
        resendSignupConfirmation,
        resetPasswordForEmail,
        updatePassword,
        signOut,
        refreshProfile,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextType {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}

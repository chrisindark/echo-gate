'use client';

import { useAuth } from '@/context/auth-context';
import {
  addOrgMember,
  canGrantOrgScopes,
  createOrganization,
  DEFAULT_ORG_SCOPES,
  deleteOrganization,
  hasOrgScope,
  listOrgMembers,
  listOrgScopes,
  MemberStatus,
  ORG_SCOPE_PRESETS,
  ORG_WILDCARD_SCOPE,
  OrganizationMember,
  OrganizationWithMembership,
  removeOrgMember,
  updateOrganization,
  updateOrgMember,
  validateOrgSlug,
  acceptOrgInvitation,
} from '@/lib/orgs-api';
import {
  Badge,
  Button,
  Card,
  Dialog,
  Heading,
  Text,
  TextField,
} from '@radix-ui/themes';
import {
  AlertTriangle,
  Building2,
  Check,
  CheckCircle2,
  Copy,
  KeyRound,
  LogIn,
  MailCheck,
  Pencil,
  Plus,
  RefreshCw,
  Shield,
  ShieldCheck,
  Trash2,
  UserCheck,
  UserPlus,
  Users,
} from 'lucide-react';
import Link from 'next/link';
import React, { useCallback, useEffect, useId, useMemo, useState } from 'react';

function formatDate(isoString?: string | null): string {
  if (!isoString) return '—';
  try {
    return new Date(isoString).toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    });
  } catch {
    return isoString;
  }
}

function statusBadgeColor(status: string): 'green' | 'amber' | 'red' | 'gray' {
  switch (status) {
    case 'active':
      return 'green';
    case 'invited':
      return 'amber';
    case 'suspended':
      return 'red';
    default:
      return 'gray';
  }
}

export function OrganizationsManager() {
  const {
    user,
    accessToken,
    tenantId,
    isConfigured,
    organizations,
    pendingInvitations,
    activeOrganizationId,
    activeOrganization,
    orgsLoading,
    orgsError,
    pendingOrgProvisionError,
    dismissPendingOrgError,
    setActiveOrganizationId,
    refreshOrganizations,
  } = useAuth();

  const [selectedOrgId, setSelectedOrgId] = useState<number | null>(null);
  const [availableScopes, setAvailableScopes] = useState<string[]>([
    ...DEFAULT_ORG_SCOPES,
  ]);
  const [copiedUserId, setCopiedUserId] = useState(false);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  // Create organization dialog state
  const createNameId = useId();
  const createSlugId = useId();
  const createSlugHelpId = useId();
  const createSlugErrorId = useId();
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [createName, setCreateName] = useState('');
  const [createSlug, setCreateSlug] = useState('');
  const [createSlugError, setCreateSlugError] = useState<string | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);
  const [isCreatingOrg, setIsCreatingOrg] = useState(false);

  // Edit organization dialog state
  const editNameId = useId();
  const editSlugId = useId();
  const [isEditOrgOpen, setIsEditOrgOpen] = useState(false);
  const [editName, setEditName] = useState('');
  const [editSlug, setEditSlug] = useState('');
  const [editSlugError, setEditSlugError] = useState<string | null>(null);
  const [editOrgError, setEditOrgError] = useState<string | null>(null);
  const [isUpdatingOrg, setIsUpdatingOrg] = useState(false);

  // Delete organization confirmation dialog state
  const deleteConfirmId = useId();
  const [isDeleteOrgOpen, setIsDeleteOrgOpen] = useState(false);
  const [deleteConfirmName, setDeleteConfirmName] = useState('');
  const [deleteOrgError, setDeleteOrgError] = useState<string | null>(null);
  const [isDeletingOrg, setIsDeletingOrg] = useState(false);

  // Members state
  const [members, setMembers] = useState<OrganizationMember[]>([]);
  const [membersLoading, setMembersLoading] = useState(false);
  const [membersError, setMembersError] = useState<string | null>(null);

  // Add member dialog state
  const addMemberUserIdInput = useId();
  const addMemberEmailInput = useId();
  const [isAddMemberOpen, setIsAddMemberOpen] = useState(false);
  const [newMemberUserId, setNewMemberUserId] = useState('');
  const [newMemberEmail, setNewMemberEmail] = useState('');
  const [newMemberStatus, setNewMemberStatus] =
    useState<MemberStatus>('invited');
  const [newMemberScopes, setNewMemberScopes] = useState<string[]>([
    'keys:read',
    'usage:read',
    'quota:read',
    'gateway:read',
  ]);
  const [addMemberError, setAddMemberError] = useState<string | null>(null);
  const [isAddingMember, setIsAddingMember] = useState(false);

  // Edit member dialog state
  const [editingMember, setEditingMember] = useState<OrganizationMember | null>(
    null
  );
  const [editMemberStatus, setEditMemberStatus] =
    useState<MemberStatus>('active');
  const [editMemberScopes, setEditMemberScopes] = useState<string[]>([]);
  const [editMemberError, setEditMemberError] = useState<string | null>(null);
  const [isUpdatingMember, setIsUpdatingMember] = useState(false);

  // Remove member confirmation dialog state
  const [removingMember, setRemovingMember] =
    useState<OrganizationMember | null>(null);
  const [removeMemberError, setRemoveMemberError] = useState<string | null>(
    null
  );
  const [isRemovingMember, setIsRemovingMember] = useState(false);

  // Accepting invitation state
  const [acceptingOrgId, setAcceptingOrgId] = useState<number | null>(null);

  const inspectedOrg: OrganizationWithMembership | null = useMemo(() => {
    if (selectedOrgId !== null) {
      const found = organizations.find((o) => o.id === selectedOrgId);
      if (found) return found;
    }
    if (activeOrganization) return activeOrganization;
    return organizations[0] ?? null;
  }, [organizations, selectedOrgId, activeOrganization]);

  const canReadMembers = inspectedOrg
    ? hasOrgScope(inspectedOrg.scopes, 'members:read')
    : false;
  const canWriteMembers = inspectedOrg
    ? hasOrgScope(inspectedOrg.scopes, 'members:write')
    : false;
  const canEditOrg = inspectedOrg
    ? hasOrgScope(inspectedOrg.scopes, 'org:write')
    : false;
  const canDeleteOrg = inspectedOrg
    ? hasOrgScope(inspectedOrg.scopes, ORG_WILDCARD_SCOPE)
    : false;

  // Fetch known scopes catalog once per session
  useEffect(() => {
    if (!accessToken) return;
    let ignore = false;
    listOrgScopes(accessToken)
      .then((scopes) => {
        if (!ignore && Array.isArray(scopes) && scopes.length > 0) {
          setAvailableScopes(scopes);
        }
      })
      .catch(() => {
        // Fallback to DEFAULT_ORG_SCOPES
      });
    return () => {
      ignore = true;
    };
  }, [accessToken]);

  const loadMembers = useCallback(async () => {
    if (!accessToken || !inspectedOrg || !canReadMembers) {
      setMembers([]);
      setMembersError(null);
      return;
    }
    setMembersLoading(true);
    setMembersError(null);
    try {
      const rows = await listOrgMembers(accessToken, inspectedOrg.id);
      setMembers(rows);
    } catch (err: unknown) {
      setMembersError(
        err instanceof Error ? err.message : 'Failed to load members.'
      );
      setMembers([]);
    } finally {
      setMembersLoading(false);
    }
  }, [accessToken, inspectedOrg, canReadMembers]);

  const displayedMembers = useMemo(
    () =>
      inspectedOrg
        ? members.filter((member) => member.org_id === inspectedOrg.id)
        : [],
    [members, inspectedOrg]
  );

  useEffect(() => {
    if (!accessToken || !inspectedOrg || !canReadMembers) {
      return;
    }
    let ignore = false;
    listOrgMembers(accessToken, inspectedOrg.id)
      .then((rows) => {
        if (!ignore) {
          setMembers(rows);
          setMembersError(null);
          setMembersLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (!ignore) {
          setMembersError(
            err instanceof Error ? err.message : 'Failed to load members.'
          );
          setMembers([]);
          setMembersLoading(false);
        }
      });
    return () => {
      ignore = true;
    };
  }, [accessToken, inspectedOrg, canReadMembers]);

  const handleCopyUserId = () => {
    if (!user?.id) return;
    navigator.clipboard.writeText(user.id);
    setCopiedUserId(true);
    setTimeout(() => setCopiedUserId(false), 2000);
  };

  const handleCreateOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!accessToken) return;

    const trimmedName = createName.trim();
    if (!trimmedName) {
      setCreateError('Please enter an organization name.');
      return;
    }
    const slugErr = validateOrgSlug(createSlug);
    if (slugErr) {
      setCreateSlugError(slugErr);
      return;
    }

    setIsCreatingOrg(true);
    setCreateError(null);
    setActionError(null);
    try {
      const created = await createOrganization(accessToken, {
        name: trimmedName,
        slug: createSlug.trim() ? createSlug.trim().toLowerCase() : null,
      });
      await refreshOrganizations();
      setSelectedOrgId(created.id);
      setActiveOrganizationId(created.id);
      setIsCreateOpen(false);
      setCreateName('');
      setCreateSlug('');
      setCreateSlugError(null);
      setActionSuccess(
        `Created organization "${created.name}" and switched active workspace.`
      );
    } catch (err: unknown) {
      setCreateError(
        err instanceof Error ? err.message : 'Failed to create organization.'
      );
    } finally {
      setIsCreatingOrg(false);
    }
  };

  const openEditOrg = () => {
    if (!inspectedOrg) return;
    setEditName(inspectedOrg.name);
    setEditSlug(inspectedOrg.slug || '');
    setEditSlugError(null);
    setEditOrgError(null);
    setIsEditOrgOpen(true);
  };

  const handleUpdateOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!accessToken || !inspectedOrg) return;

    const trimmedName = editName.trim();
    if (!trimmedName) {
      setEditOrgError('Organization name cannot be empty.');
      return;
    }
    const slugErr = validateOrgSlug(editSlug);
    if (slugErr) {
      setEditSlugError(slugErr);
      return;
    }

    setIsUpdatingOrg(true);
    setEditOrgError(null);
    try {
      const updated = await updateOrganization(accessToken, inspectedOrg.id, {
        name: trimmedName,
        slug: editSlug.trim() ? editSlug.trim().toLowerCase() : null,
      });
      await refreshOrganizations();
      setIsEditOrgOpen(false);
      setActionSuccess(`Updated organization "${updated.name}".`);
    } catch (err: unknown) {
      setEditOrgError(
        err instanceof Error ? err.message : 'Failed to update organization.'
      );
    } finally {
      setIsUpdatingOrg(false);
    }
  };

  const handleDeleteOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!accessToken || !inspectedOrg) return;
    if (deleteConfirmName.trim() !== inspectedOrg.name) {
      setDeleteOrgError(
        `Type "${inspectedOrg.name}" exactly to confirm deletion.`
      );
      return;
    }

    setIsDeletingOrg(true);
    setDeleteOrgError(null);
    try {
      const deletedName = inspectedOrg.name;
      await deleteOrganization(accessToken, inspectedOrg.id);
      setSelectedOrgId(null);
      await refreshOrganizations();
      setIsDeleteOrgOpen(false);
      setDeleteConfirmName('');
      setActionSuccess(
        `Deleted organization "${deletedName}" and purged its tenant data.`
      );
    } catch (err: unknown) {
      setDeleteOrgError(
        err instanceof Error ? err.message : 'Failed to delete organization.'
      );
    } finally {
      setIsDeletingOrg(false);
    }
  };

  const handleAcceptInvite = async (org: OrganizationWithMembership) => {
    if (!accessToken) return;
    setAcceptingOrgId(org.id);
    setActionError(null);
    setActionSuccess(null);
    try {
      await acceptOrgInvitation(accessToken, org.id);
      await refreshOrganizations();
      setSelectedOrgId(org.id);
      setActiveOrganizationId(org.id);
      setActionSuccess(
        `Joined "${org.name}" and switched active workspace to it.`
      );
    } catch (err: unknown) {
      setActionError(
        err instanceof Error ? err.message : 'Failed to accept invitation.'
      );
    } finally {
      setAcceptingOrgId(null);
    }
  };

  const toggleScopeSelection = (
    scope: string,
    current: string[],
    setter: React.Dispatch<React.SetStateAction<string[]>>
  ) => {
    if (scope === ORG_WILDCARD_SCOPE) {
      setter((prev) =>
        prev.includes(ORG_WILDCARD_SCOPE) ? ['org:read'] : [ORG_WILDCARD_SCOPE]
      );
      return;
    }
    setter((prev) => {
      const withoutWildcard = prev.filter((s) => s !== ORG_WILDCARD_SCOPE);
      if (withoutWildcard.includes(scope)) {
        return withoutWildcard.filter((s) => s !== scope);
      }
      return [...withoutWildcard, scope];
    });
  };

  const openAddMember = () => {
    if (!inspectedOrg) return;
    const defaultScopes = ['keys:read', 'usage:read', 'quota:read'].filter((s) =>
      hasOrgScope(inspectedOrg.scopes, s)
    );
    setNewMemberUserId('');
    setNewMemberEmail('');
    setNewMemberStatus('invited');
    setNewMemberScopes(
      defaultScopes.length > 0
        ? defaultScopes
        : inspectedOrg.scopes.slice(0, 1)
    );
    setAddMemberError(null);
    setIsAddMemberOpen(true);
  };

  const handleAddMember = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!accessToken || !inspectedOrg) return;
    const trimmedUserId = newMemberUserId.trim();
    if (!trimmedUserId) {
      setAddMemberError('Supabase User ID is required.');
      return;
    }
    if (newMemberScopes.length === 0) {
      setAddMemberError('Select at least one organization scope.');
      return;
    }

    setIsAddingMember(true);
    setAddMemberError(null);
    try {
      await addOrgMember(accessToken, inspectedOrg.id, {
        user_id: trimmedUserId,
        email: newMemberEmail.trim() || null,
        scopes: newMemberScopes,
        status: newMemberStatus,
      });
      setIsAddMemberOpen(false);
      setActionSuccess(
        newMemberStatus === 'invited'
          ? `Invitation created for ${newMemberEmail.trim() || trimmedUserId}.`
          : `Added ${newMemberEmail.trim() || trimmedUserId} to ${inspectedOrg.name}.`
      );
      await loadMembers();
    } catch (err: unknown) {
      setAddMemberError(
        err instanceof Error ? err.message : 'Failed to add member.'
      );
    } finally {
      setIsAddingMember(false);
    }
  };

  const openEditMember = (member: OrganizationMember) => {
    setEditingMember(member);
    setEditMemberStatus(
      (member.status as MemberStatus) || 'active'
    );
    setEditMemberScopes(member.scopes);
    setEditMemberError(null);
  };

  const handleUpdateMember = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!accessToken || !inspectedOrg || !editingMember) return;
    if (editMemberScopes.length === 0) {
      setEditMemberError('At least one scope must remain selected.');
      return;
    }

    setIsUpdatingMember(true);
    setEditMemberError(null);
    try {
      await updateOrgMember(accessToken, inspectedOrg.id, editingMember.id, {
        scopes: editMemberScopes,
        status: editMemberStatus,
      });
      setEditingMember(null);
      await loadMembers();
      if (editingMember.user_id === user?.id) {
        await refreshOrganizations();
      }
      setActionSuccess('Updated member permissions.');
    } catch (err: unknown) {
      setEditMemberError(
        err instanceof Error ? err.message : 'Failed to update member.'
      );
    } finally {
      setIsUpdatingMember(false);
    }
  };

  const handleRemoveMember = async () => {
    if (!accessToken || !inspectedOrg || !removingMember) return;
    setIsRemovingMember(true);
    setRemoveMemberError(null);
    try {
      const removedLabel = removingMember.email || removingMember.user_id;
      await removeOrgMember(accessToken, inspectedOrg.id, removingMember.id);
      setRemovingMember(null);
      await loadMembers();
      if (removingMember.user_id === user?.id) {
        await refreshOrganizations();
      }
      setActionSuccess(`Removed member ${removedLabel}.`);
    } catch (err: unknown) {
      setRemoveMemberError(
        err instanceof Error ? err.message : 'Failed to remove member.'
      );
    } finally {
      setIsRemovingMember(false);
    }
  };

  if (!user) {
    return (
      <div className="flex-1 overflow-y-auto p-4 sm:p-6 md:p-10 bg-background">
        <div className="max-w-4xl mx-auto space-y-6">
          <div className="border-b border-border/60 pb-6 flex items-center gap-3">
            <div className="p-2.5 rounded-xl bg-primary/10 text-primary border border-primary/20">
              <Building2 className="w-6 h-6" aria-hidden="true" />
            </div>
            <div>
              <Heading as="h1" size="7" className="tracking-tight">
                Organizations &amp; Workspaces
              </Heading>
              <Text color="gray" size="2" mt="1" as="p">
                Create shared organization tenants, invite members with scoped
                permissions, and switch workspaces across the console.
              </Text>
            </div>
          </div>

          <Card size="3" className="p-6 sm:p-8 border-border/80 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div className="space-y-1.5">
                <Heading as="h2" size="4">
                  Sign in to manage organizations
                </Heading>
                <Text size="2" color="gray" as="p" className="max-w-xl">
                  {isConfigured
                    ? 'Organization memberships and invitations are bound to your Supabase user account. Sign in or create an account to create a team workspace or accept pending invites.'
                    : 'Supabase Auth is not configured in this environment. Configure NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY to enable user accounts and organizations.'}
                </Text>
              </div>
              {isConfigured && (
                <div className="flex flex-wrap items-center gap-2.5 shrink-0">
                  <Link
                    href="/login?next=/orgs"
                    className="inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-xs sm:text-sm font-semibold text-white bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 shadow-sm shadow-blue-500/20"
                  >
                    <LogIn className="w-4 h-4" aria-hidden="true" />
                    <span>Sign in</span>
                  </Link>
                  <Link
                    href="/signup?next=/orgs"
                    className="inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-xs sm:text-sm font-semibold border border-border bg-card hover:bg-muted text-foreground"
                  >
                    <UserPlus
                      className="w-4 h-4 text-primary"
                      aria-hidden="true"
                    />
                    <span>Create Account</span>
                  </Link>
                </div>
              )}
            </div>
          </Card>
        </div>
      </div>
    );
  }

  return (
    <div className="flex-1 overflow-y-auto p-4 sm:p-6 md:p-10 bg-background">
      <div className="max-w-5xl mx-auto space-y-6">
        {/* Header */}
        <div className="border-b border-border/60 pb-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2.5 rounded-xl bg-primary/10 text-primary border border-primary/20">
              <Building2 className="w-6 h-6" aria-hidden="true" />
            </div>
            <div>
              <Heading as="h1" size="7" className="tracking-tight">
                Organizations &amp; Workspaces
              </Heading>
              <Text color="gray" size="2" mt="1" as="p">
                Switch between your personal tenant and shared organizations, or
                manage members and scoped permissions.
              </Text>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <Button
              type="button"
              variant="soft"
              color="gray"
              onClick={() => {
                void refreshOrganizations();
                void loadMembers();
              }}
              disabled={orgsLoading}
              className="cursor-pointer"
            >
              <RefreshCw
                className={`w-3.5 h-3.5 ${orgsLoading ? 'animate-spin' : ''}`}
                aria-hidden="true"
              />
              <span>Refresh</span>
            </Button>

            <Dialog.Root open={isCreateOpen} onOpenChange={setIsCreateOpen}>
              <Dialog.Trigger>
                <button
                  type="button"
                  className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-white bg-gradient-to-r from-blue-600 via-indigo-600 to-blue-500 hover:from-blue-500 hover:to-indigo-500 shadow-md shadow-blue-500/20 cursor-pointer"
                >
                  <Plus className="w-4 h-4" aria-hidden="true" />
                  <span>New Organization</span>
                </button>
              </Dialog.Trigger>

              <Dialog.Content
                maxWidth="460px"
                className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
              >
                <Dialog.Title>Create Organization</Dialog.Title>
                <Dialog.Description size="2" mb="4">
                  Each organization provisions its own isolated{' '}
                  <code className="font-mono text-xs">org_...</code> tenant for
                  API keys, BYOK credentials, traces, and semantic cache.
                </Dialog.Description>

                <form onSubmit={handleCreateOrg} className="space-y-4">
                  {createError && (
                    <div
                      role="status"
                      aria-live="polite"
                      className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
                    >
                      <AlertTriangle
                        className="w-4 h-4 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{createError}</span>
                    </div>
                  )}

                  <div className="space-y-1.5">
                    <label
                      htmlFor={createNameId}
                      className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                    >
                      Organization name
                    </label>
                    <input
                      id={createNameId}
                      name="name"
                      type="text"
                      required
                      maxLength={120}
                      autoFocus
                      value={createName}
                      onChange={(e) => {
                        setCreateName(e.target.value);
                        if (createError) setCreateError(null);
                      }}
                      placeholder="Acme AI"
                      className="w-full min-h-11 rounded-xl border border-border bg-background/60 px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground/70 focus-visible:outline-2 focus-visible:outline-primary"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor={createSlugId}
                      className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                    >
                      Slug (optional)
                    </label>
                    <p
                      id={createSlugHelpId}
                      className="text-xs text-muted-foreground"
                    >
                      Lowercase letters, numbers, and hyphens (e.g.{' '}
                      <code className="font-mono">acme-ai</code>). Leave blank
                      to omit.
                    </p>
                    <input
                      id={createSlugId}
                      name="slug"
                      type="text"
                      maxLength={120}
                      autoCorrect="off"
                      autoCapitalize="none"
                      spellCheck={false}
                      value={createSlug}
                      onChange={(e) => {
                        setCreateSlug(e.target.value);
                        if (createSlugError) setCreateSlugError(null);
                      }}
                      onBlur={() =>
                        setCreateSlugError(validateOrgSlug(createSlug))
                      }
                      placeholder="acme-ai"
                      aria-invalid={createSlugError ? 'true' : 'false'}
                      aria-describedby={
                        createSlugError
                          ? `${createSlugHelpId} ${createSlugErrorId}`
                          : createSlugHelpId
                      }
                      className="w-full min-h-11 rounded-xl border border-border bg-background/60 px-3 py-2 text-sm font-mono text-foreground placeholder:text-muted-foreground/70 focus-visible:outline-2 focus-visible:outline-primary"
                    />
                    {createSlugError && (
                      <p
                        id={createSlugErrorId}
                        className="text-xs text-destructive"
                      >
                        {createSlugError}
                      </p>
                    )}
                  </div>

                  <div className="flex justify-end gap-2 pt-2">
                    <Dialog.Close>
                      <Button
                        type="button"
                        variant="soft"
                        color="gray"
                        className="cursor-pointer"
                      >
                        Cancel
                      </Button>
                    </Dialog.Close>
                    <button
                      type="submit"
                      disabled={isCreatingOrg}
                      className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold text-white bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 disabled:opacity-50 cursor-pointer"
                    >
                      <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>
                        {isCreatingOrg ? 'Creating...' : 'Create Organization'}
                      </span>
                    </button>
                  </div>
                </form>
              </Dialog.Content>
            </Dialog.Root>
          </div>
        </div>

        {/* Status Feedback */}
        {pendingOrgProvisionError && (
          <div
            role="status"
            aria-live="polite"
            className="p-3.5 rounded-xl bg-warning-surface border border-warning-border text-warning text-xs flex items-center justify-between gap-3"
          >
            <div className="flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
              <span>{pendingOrgProvisionError}</span>
            </div>
            <button
              type="button"
              onClick={dismissPendingOrgError}
              className="text-xs underline cursor-pointer shrink-0"
            >
              Dismiss
            </button>
          </div>
        )}

        {(orgsError || actionError) && (
          <div
            role="status"
            aria-live="polite"
            className="p-3.5 rounded-xl bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
          >
            <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
            <span>{actionError || orgsError}</span>
          </div>
        )}

        {actionSuccess && (
          <div
            role="status"
            aria-live="polite"
            className="p-3.5 rounded-xl bg-success-surface border border-success-border text-success text-xs flex items-center gap-2"
          >
            <CheckCircle2 className="w-4 h-4 shrink-0" aria-hidden="true" />
            <span>{actionSuccess}</span>
          </div>
        )}

        {/* Caller Identity & Shareable User ID */}
        <Card size="2" className="p-4 sm:p-5 border-border/80">
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <Text size="2" weight="bold">
                  Active Workspace:
                </Text>
                <Badge
                  size="2"
                  color={activeOrganization ? 'blue' : 'gray'}
                  variant="surface"
                >
                  {activeOrganization
                    ? activeOrganization.name
                    : 'Personal Tenant'}
                </Badge>
                {tenantId && (
                  <code className="font-mono text-[11px] bg-muted/60 px-2 py-0.5 rounded text-muted-foreground">
                    {tenantId}
                  </code>
                )}
              </div>
              <Text size="1" color="gray" as="p">
                Signed in as{' '}
                <span className="text-foreground font-medium">
                  {user.email}
                </span>
                . Share your Supabase User ID with an org admin to be added or
                invited.
              </Text>
            </div>

            <div className="flex items-center gap-2 bg-muted/40 border border-border rounded-xl px-3 py-2 shrink-0">
              <div className="text-[11px] min-w-0">
                <div className="text-muted-foreground">Your User ID</div>
                <code className="font-mono text-xs text-foreground break-all">
                  {user.id}
                </code>
              </div>
              <button
                type="button"
                onClick={handleCopyUserId}
                aria-label="Copy your User ID"
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border bg-card hover:bg-muted text-xs font-medium text-foreground cursor-pointer shrink-0"
              >
                {copiedUserId ? (
                  <>
                    <Check
                      className="w-3.5 h-3.5 text-success"
                      aria-hidden="true"
                    />
                    <span>Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Copy</span>
                  </>
                )}
              </button>
            </div>
          </div>
        </Card>

        {/* Pending Invitations */}
        {pendingInvitations.length > 0 && (
          <Card
            size="3"
            className="p-5 sm:p-6 border-warning-border bg-warning-surface/30 space-y-4"
          >
            <div className="flex items-center gap-2.5">
              <MailCheck
                className="w-5 h-5 text-warning shrink-0"
                aria-hidden="true"
              />
              <div>
                <Heading as="h2" size="4">
                  Pending Organization Invitations (
                  {pendingInvitations.length})
                </Heading>
                <Text size="2" color="gray" as="p">
                  Accept an invitation to activate your membership and start
                  operating inside that organization.
                </Text>
              </div>
            </div>

            <ul className="space-y-3">
              {pendingInvitations.map((invite) => (
                <li
                  key={invite.id}
                  className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3.5 rounded-xl border border-border bg-card"
                >
                  <div className="space-y-1.5 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm text-foreground">
                        {invite.name}
                      </span>
                      {invite.slug && (
                        <code className="font-mono text-[11px] bg-muted px-1.5 py-0.5 rounded text-muted-foreground">
                          {invite.slug}
                        </code>
                      )}
                      <Badge size="1" color="amber" variant="soft">
                        Invited
                      </Badge>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {invite.scopes.map((scope) => (
                        <Badge
                          key={scope}
                          size="1"
                          color="blue"
                          variant="outline"
                          className="font-mono text-[10px]"
                        >
                          {scope}
                        </Badge>
                      ))}
                    </div>
                  </div>

                  <button
                    type="button"
                    disabled={acceptingOrgId === invite.id}
                    onClick={() => handleAcceptInvite(invite)}
                    className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold text-white bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 disabled:opacity-50 cursor-pointer shrink-0"
                  >
                    <UserCheck className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>
                      {acceptingOrgId === invite.id
                        ? 'Accepting...'
                        : 'Accept Invitation'}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        )}

        {/* Workspaces Grid: Personal + Active Organizations */}
        <section aria-labelledby="workspaces-heading" className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <Heading as="h2" id="workspaces-heading" size="4">
              Your Workspaces
            </Heading>
            <Text size="1" color="gray">
              Select which workspace powers Playground, Conversations,
              Analytics, Traces, API Keys, and BYOK credentials.
            </Text>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {/* Personal Workspace Card */}
            <Card
              size="2"
              className={`p-4 border transition-colors ${
                activeOrganizationId === null
                  ? 'border-primary/50 bg-primary/[0.04]'
                  : 'border-border/80'
              }`}
            >
              <div className="flex items-start justify-between gap-3">
                <div className="space-y-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-sm text-foreground">
                      Personal Tenant
                    </span>
                    {activeOrganizationId === null && (
                      <Badge size="1" color="green" variant="surface">
                        Active
                      </Badge>
                    )}
                  </div>
                  <div className="font-mono text-[11px] text-muted-foreground truncate">
                    {`usr_${user.id}`}
                  </div>
                  <Text size="1" color="gray" as="p">
                    Isolated personal workspace with full self-service access.
                  </Text>
                </div>
                <Button
                  type="button"
                  size="1"
                  variant={activeOrganizationId === null ? 'soft' : 'outline'}
                  color={activeOrganizationId === null ? 'green' : 'blue'}
                  disabled={activeOrganizationId === null}
                  onClick={() => setActiveOrganizationId(null)}
                  className="cursor-pointer shrink-0"
                >
                  {activeOrganizationId === null
                    ? 'Active'
                    : 'Switch to Personal'}
                </Button>
              </div>
            </Card>

            {/* Organization Cards */}
            {organizations.map((org) => {
              const isActive = activeOrganizationId === org.id;
              const isInspected = inspectedOrg?.id === org.id;
              return (
                <Card
                  key={org.id}
                  size="2"
                  className={`p-4 border transition-colors ${
                    isActive
                      ? 'border-primary/50 bg-primary/[0.04]'
                      : isInspected
                        ? 'border-border bg-muted/20'
                        : 'border-border/80'
                  }`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="space-y-1.5 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => setSelectedOrgId(org.id)}
                          className="font-semibold text-sm text-foreground hover:text-primary transition-colors text-left cursor-pointer"
                        >
                          {org.name}
                        </button>
                        {org.slug && (
                          <code className="font-mono text-[11px] bg-muted px-1.5 py-0.5 rounded text-muted-foreground">
                            {org.slug}
                          </code>
                        )}
                        {isActive && (
                          <Badge size="1" color="green" variant="surface">
                            Active
                          </Badge>
                        )}
                      </div>
                      <div className="font-mono text-[11px] text-muted-foreground truncate">
                        {org.tenant_id}
                      </div>
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {org.scopes.slice(0, 4).map((scope) => (
                          <Badge
                            key={scope}
                            size="1"
                            color="blue"
                            variant="soft"
                            className="font-mono text-[10px]"
                          >
                            {scope}
                          </Badge>
                        ))}
                        {org.scopes.length > 4 && (
                          <Badge
                            size="1"
                            color="gray"
                            variant="soft"
                            className="font-mono text-[10px]"
                          >
                            +{org.scopes.length - 4} more
                          </Badge>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-col items-end gap-1.5 shrink-0">
                      <Button
                        type="button"
                        size="1"
                        variant={isActive ? 'soft' : 'solid'}
                        color={isActive ? 'green' : 'blue'}
                        disabled={isActive}
                        onClick={() => {
                          setSelectedOrgId(org.id);
                          setActiveOrganizationId(org.id);
                        }}
                        className="cursor-pointer"
                      >
                        {isActive ? 'Active' : 'Use Workspace'}
                      </Button>
                      <button
                        type="button"
                        onClick={() => setSelectedOrgId(org.id)}
                        className="text-[11px] text-muted-foreground hover:text-foreground underline cursor-pointer"
                      >
                        {isInspected ? 'Inspecting' : 'Manage'}
                      </button>
                    </div>
                  </div>
                </Card>
              );
            })}
          </div>

          {organizations.length === 0 && !orgsLoading && (
            <Card size="2" className="p-6 border-dashed border-border text-center space-y-2">
              <Text size="2" color="gray" as="p">
                You are not an active member of any organization yet. Create a
                new organization above or accept a pending invitation.
              </Text>
            </Card>
          )}
        </section>

        {/* Selected Organization Management */}
        {inspectedOrg && (
          <Card size="3" className="p-5 sm:p-7 border-border/80 space-y-6">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-5 border-b border-border/50">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2.5">
                  <div className="p-2 rounded-xl bg-primary/10 text-primary border border-primary/20 shrink-0">
                    <Users className="w-5 h-5" aria-hidden="true" />
                  </div>
                  <Heading as="h2" size="5" className="tracking-tight">
                    {inspectedOrg.name}
                  </Heading>
                  {inspectedOrg.slug && (
                    <Badge size="1" color="gray" variant="surface" className="font-mono">
                      {inspectedOrg.slug}
                    </Badge>
                  )}
                  <Badge size="1" color="blue" variant="soft" className="font-mono">
                    ID #{inspectedOrg.id}
                  </Badge>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                  <span>Tenant ID:</span>
                  <code className="font-mono text-foreground bg-muted/60 px-1.5 py-0.5 rounded">
                    {inspectedOrg.tenant_id}
                  </code>
                  <span>· Created {formatDate(inspectedOrg.created_at)}</span>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <Link
                  href="/settings"
                  onClick={() => setActiveOrganizationId(inspectedOrg.id)}
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium border border-border bg-card hover:bg-muted text-foreground"
                >
                  <KeyRound
                    className="w-3.5 h-3.5 text-primary"
                    aria-hidden="true"
                  />
                  <span>Manage Keys &amp; BYOK</span>
                </Link>

                {canEditOrg && (
                  <Button
                    type="button"
                    size="2"
                    variant="soft"
                    color="gray"
                    onClick={openEditOrg}
                    className="cursor-pointer"
                  >
                    <Pencil className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Edit</span>
                  </Button>
                )}

                {canDeleteOrg && (
                  <Button
                    type="button"
                    size="2"
                    variant="soft"
                    color="red"
                    onClick={() => {
                      setDeleteConfirmName('');
                      setDeleteOrgError(null);
                      setIsDeleteOrgOpen(true);
                    }}
                    className="cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Delete</span>
                  </Button>
                )}
              </div>
            </div>

            {/* Your Scopes */}
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                <ShieldCheck className="w-3.5 h-3.5 text-primary" aria-hidden="true" />
                <span>Your Granted Scopes</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {inspectedOrg.scopes.map((scope) => (
                  <Badge
                    key={scope}
                    size="1"
                    color="blue"
                    variant="surface"
                    className="font-mono text-[11px]"
                  >
                    {scope}
                  </Badge>
                ))}
              </div>
            </div>

            {/* Members Section */}
            <div className="space-y-4 pt-2 border-t border-border/50">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div>
                  <Heading as="h3" size="4">
                    Members
                  </Heading>
                  <Text size="1" color="gray">
                    Control which Supabase users can access this organization
                    and their scoped permissions.
                  </Text>
                </div>
                {canWriteMembers && (
                  <button
                    type="button"
                    onClick={openAddMember}
                    className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold text-white bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 shadow-sm shadow-blue-500/20 cursor-pointer shrink-0"
                  >
                    <UserPlus className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Add Member</span>
                  </button>
                )}
              </div>

              {!canReadMembers ? (
                <div className="p-4 rounded-xl border border-border bg-muted/30 text-xs text-muted-foreground flex items-center gap-2">
                  <Shield className="w-4 h-4 shrink-0" aria-hidden="true" />
                  <span>
                    Viewing the organization member directory requires the{' '}
                    <code className="font-mono text-foreground">
                      members:read
                    </code>{' '}
                    scope.
                  </span>
                </div>
              ) : membersError ? (
                <div
                  role="status"
                  aria-live="polite"
                  className="p-3.5 rounded-xl bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
                >
                  <AlertTriangle
                    className="w-4 h-4 shrink-0"
                    aria-hidden="true"
                  />
                  <span>{membersError}</span>
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs border-collapse">
                    <caption className="sr-only">
                      Members of {inspectedOrg.name}
                    </caption>
                    <thead>
                      <tr className="border-b border-border/60 text-muted-foreground uppercase tracking-wider text-[11px]">
                        <th scope="col" className="py-2.5 px-3">
                          Member
                        </th>
                        <th scope="col" className="py-2.5 px-3">
                          Status
                        </th>
                        <th scope="col" className="py-2.5 px-3">
                          Scopes
                        </th>
                        <th scope="col" className="py-2.5 px-3">
                          Added
                        </th>
                        {canWriteMembers && (
                          <th scope="col" className="py-2.5 px-3 text-right">
                            Actions
                          </th>
                        )}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/40">
                      {membersLoading ? (
                        <tr>
                          <td
                            colSpan={canWriteMembers ? 5 : 4}
                            className="py-8 text-center text-muted-foreground"
                          >
                            <div className="inline-flex items-center gap-2">
                              <RefreshCw
                                className="w-4 h-4 animate-spin text-primary"
                                aria-hidden="true"
                              />
                              <span>Loading members...</span>
                            </div>
                          </td>
                        </tr>
                      ) : displayedMembers.length === 0 ? (
                        <tr>
                          <td
                            colSpan={canWriteMembers ? 5 : 4}
                            className="py-8 text-center text-muted-foreground"
                          >
                            No members found.
                          </td>
                        </tr>
                      ) : (
                        displayedMembers.map((member) => {
                          const canModifyThisMember =
                            canWriteMembers &&
                            canGrantOrgScopes(
                              inspectedOrg.scopes,
                              member.scopes
                            );
                          return (
                            <tr
                              key={member.id}
                              className="hover:bg-muted/30 transition-colors"
                            >
                              <td className="py-3 px-3">
                                <div className="font-medium text-foreground">
                                  {member.email || 'No email provided'}
                                  {member.user_id === user.id && (
                                    <Badge
                                      size="1"
                                      color="blue"
                                      variant="soft"
                                      className="ml-2"
                                    >
                                      You
                                    </Badge>
                                  )}
                                </div>
                                <div className="font-mono text-[11px] text-muted-foreground">
                                  {member.user_id}
                                </div>
                              </td>
                              <td className="py-3 px-3">
                                <Badge
                                  size="1"
                                  color={statusBadgeColor(member.status)}
                                  variant="soft"
                                  className="capitalize"
                                >
                                  {member.status}
                                </Badge>
                              </td>
                              <td className="py-3 px-3">
                                <div className="flex flex-wrap gap-1">
                                  {member.scopes.map((scope) => (
                                    <Badge
                                      key={scope}
                                      size="1"
                                      color="gray"
                                      variant="surface"
                                      className="font-mono text-[10px]"
                                    >
                                      {scope}
                                    </Badge>
                                  ))}
                                </div>
                              </td>
                              <td className="py-3 px-3 text-muted-foreground">
                                {formatDate(member.created_at)}
                              </td>
                              {canWriteMembers && (
                                <td className="py-3 px-3 text-right space-x-2 whitespace-nowrap">
                                  {canModifyThisMember ? (
                                    <>
                                      <button
                                        type="button"
                                        onClick={() => openEditMember(member)}
                                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-border bg-card hover:bg-muted text-xs font-medium text-foreground cursor-pointer"
                                      >
                                        <Pencil
                                          className="w-3 h-3"
                                          aria-hidden="true"
                                        />
                                        <span>Edit</span>
                                      </button>
                                      <button
                                        type="button"
                                        onClick={() => {
                                          setRemoveMemberError(null);
                                          setRemovingMember(member);
                                        }}
                                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-destructive/20 bg-destructive/5 hover:bg-destructive/15 text-xs font-medium text-destructive cursor-pointer"
                                      >
                                        <Trash2
                                          className="w-3 h-3"
                                          aria-hidden="true"
                                        />
                                        <span>Remove</span>
                                      </button>
                                    </>
                                  ) : (
                                    <span className="text-[11px] text-muted-foreground">
                                      Higher privilege
                                    </span>
                                  )}
                                </td>
                              )}
                            </tr>
                          );
                        })
                      )}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </Card>
        )}

        {/* Edit Organization Dialog */}
        <Dialog.Root open={isEditOrgOpen} onOpenChange={setIsEditOrgOpen}>
          <Dialog.Content
            maxWidth="450px"
            className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
          >
            <Dialog.Title>Edit Organization</Dialog.Title>
            <Dialog.Description size="2" mb="4">
              Update the display name or URL slug for this workspace.
            </Dialog.Description>
            <form onSubmit={handleUpdateOrg} className="space-y-4">
              {editOrgError && (
                <div
                  role="status"
                  aria-live="polite"
                  className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
                >
                  <AlertTriangle
                    className="w-4 h-4 shrink-0"
                    aria-hidden="true"
                  />
                  <span>{editOrgError}</span>
                </div>
              )}
              <div className="space-y-1.5">
                <label
                  htmlFor={editNameId}
                  className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                >
                  Name
                </label>
                <TextField.Root
                  id={editNameId}
                  required
                  maxLength={120}
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <label
                  htmlFor={editSlugId}
                  className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                >
                  Slug (optional)
                </label>
                <TextField.Root
                  id={editSlugId}
                  maxLength={120}
                  value={editSlug}
                  onChange={(e) => {
                    setEditSlug(e.target.value);
                    if (editSlugError) setEditSlugError(null);
                  }}
                  onBlur={() => setEditSlugError(validateOrgSlug(editSlug))}
                  placeholder="acme-ai"
                  className="font-mono"
                />
                {editSlugError && (
                  <p className="text-xs text-destructive">{editSlugError}</p>
                )}
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <Dialog.Close>
                  <Button
                    type="button"
                    variant="soft"
                    color="gray"
                    className="cursor-pointer"
                  >
                    Cancel
                  </Button>
                </Dialog.Close>
                <Button
                  type="submit"
                  disabled={isUpdatingOrg}
                  className="cursor-pointer"
                >
                  {isUpdatingOrg ? 'Saving...' : 'Save Changes'}
                </Button>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Root>

        {/* Delete Organization Dialog */}
        <Dialog.Root open={isDeleteOrgOpen} onOpenChange={setIsDeleteOrgOpen}>
          <Dialog.Content
            maxWidth="460px"
            className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
          >
            <Dialog.Title className="text-destructive">
              Delete Organization
            </Dialog.Title>
            <Dialog.Description size="2" mb="4">
              This permanently deletes{' '}
              <strong>{inspectedOrg?.name}</strong>, revokes all organization
              API keys, deletes BYOK credentials and tenant data, and purges
              cached entries.
            </Dialog.Description>
            <form onSubmit={handleDeleteOrg} className="space-y-4">
              {deleteOrgError && (
                <div
                  role="status"
                  aria-live="polite"
                  className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs"
                >
                  {deleteOrgError}
                </div>
              )}
              <div className="space-y-1.5">
                <label htmlFor={deleteConfirmId} className="block text-xs">
                  Type <strong>{inspectedOrg?.name}</strong> to confirm:
                </label>
                <TextField.Root
                  id={deleteConfirmId}
                  required
                  value={deleteConfirmName}
                  onChange={(e) => setDeleteConfirmName(e.target.value)}
                  placeholder={inspectedOrg?.name}
                />
              </div>
              <div className="flex justify-end gap-2 pt-2">
                <Dialog.Close>
                  <Button
                    type="button"
                    variant="soft"
                    color="gray"
                    autoFocus
                    className="cursor-pointer"
                  >
                    Cancel
                  </Button>
                </Dialog.Close>
                <Button
                  type="submit"
                  color="red"
                  disabled={isDeletingOrg}
                  className="cursor-pointer"
                >
                  {isDeletingOrg ? 'Deleting...' : 'Delete Organization'}
                </Button>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Root>

        {/* Add Member Dialog */}
        <Dialog.Root open={isAddMemberOpen} onOpenChange={setIsAddMemberOpen}>
          <Dialog.Content
            maxWidth="540px"
            className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
          >
            <Dialog.Title>Add Organization Member</Dialog.Title>
            <Dialog.Description size="2" mb="4">
              Add a user by their Supabase User ID (found in their Organizations
              or Settings page) and assign scoped permissions.
            </Dialog.Description>

            <form onSubmit={handleAddMember} className="space-y-4">
              {addMemberError && (
                <div
                  role="status"
                  aria-live="polite"
                  className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
                >
                  <AlertTriangle
                    className="w-4 h-4 shrink-0"
                    aria-hidden="true"
                  />
                  <span>{addMemberError}</span>
                </div>
              )}

              <div className="space-y-1.5">
                <label
                  htmlFor={addMemberUserIdInput}
                  className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                >
                  Supabase User ID
                </label>
                <input
                  id={addMemberUserIdInput}
                  name="user_id"
                  type="text"
                  required
                  autoFocus
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  value={newMemberUserId}
                  onChange={(e) => setNewMemberUserId(e.target.value)}
                  placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
                  className="w-full min-h-11 rounded-xl border border-border bg-background/60 px-3 py-2 text-xs font-mono text-foreground placeholder:text-muted-foreground/70 focus-visible:outline-2 focus-visible:outline-primary"
                />
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor={addMemberEmailInput}
                  className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                >
                  Email (optional display label)
                </label>
                <input
                  id={addMemberEmailInput}
                  name="email"
                  type="email"
                  autoComplete="email"
                  value={newMemberEmail}
                  onChange={(e) => setNewMemberEmail(e.target.value)}
                  placeholder="teammate@company.com"
                  className="w-full min-h-11 rounded-xl border border-border bg-background/60 px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground/70 focus-visible:outline-2 focus-visible:outline-primary"
                />
              </div>

              <fieldset className="space-y-2">
                <legend className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                  Initial Membership Status
                </legend>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {(
                    [
                      {
                        value: 'invited',
                        label: 'Invited',
                        hint: 'Member accepts invitation when they sign in',
                      },
                      {
                        value: 'active',
                        label: 'Active immediately',
                        hint: 'Grants immediate workspace access',
                      },
                    ] as const
                  ).map((opt) => (
                    <label
                      key={opt.value}
                      className={`flex items-start gap-2.5 p-2.5 rounded-xl border cursor-pointer text-xs ${
                        newMemberStatus === opt.value
                          ? 'border-primary bg-primary/[0.05]'
                          : 'border-border bg-card'
                      }`}
                    >
                      <input
                        type="radio"
                        name="new_member_status"
                        value={opt.value}
                        checked={newMemberStatus === opt.value}
                        onChange={() => setNewMemberStatus(opt.value)}
                        className="mt-0.5 accent-primary"
                      />
                      <span>
                        <span className="font-semibold text-foreground block">
                          {opt.label}
                        </span>
                        <span className="text-muted-foreground text-[11px]">
                          {opt.hint}
                        </span>
                      </span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <fieldset className="space-y-2.5">
                <legend className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                  Scopes
                </legend>
                <div className="flex flex-wrap gap-1.5">
                  {ORG_SCOPE_PRESETS.map((preset) => {
                    const allowed = inspectedOrg
                      ? canGrantOrgScopes(inspectedOrg.scopes, preset.scopes)
                      : false;
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        disabled={!allowed}
                        title={preset.description}
                        onClick={() => setNewMemberScopes([...preset.scopes])}
                        className="px-2.5 py-1 rounded-lg border border-border bg-muted/40 hover:bg-muted text-[11px] font-medium text-foreground disabled:opacity-40 cursor-pointer"
                      >
                        {preset.label}
                      </button>
                    );
                  })}
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-48 overflow-y-auto p-2 rounded-xl border border-border/70 bg-muted/20">
                  {availableScopes.map((scope) => {
                    const canGrant = inspectedOrg
                      ? hasOrgScope(inspectedOrg.scopes, scope)
                      : false;
                    const checked =
                      newMemberScopes.includes(ORG_WILDCARD_SCOPE) ||
                      newMemberScopes.includes(scope);
                    return (
                      <label
                        key={scope}
                        className={`flex items-center gap-2 text-xs font-mono py-1 px-1.5 rounded ${
                          canGrant
                            ? 'cursor-pointer hover:bg-muted/50 text-foreground'
                            : 'opacity-40 cursor-not-allowed text-muted-foreground'
                        }`}
                      >
                        <input
                          type="checkbox"
                          disabled={!canGrant}
                          checked={checked}
                          onChange={() =>
                            toggleScopeSelection(
                              scope,
                              newMemberScopes,
                              setNewMemberScopes
                            )
                          }
                          className="accent-primary"
                        />
                        <span>{scope}</span>
                      </label>
                    );
                  })}
                </div>
              </fieldset>

              <div className="flex justify-end gap-2 pt-2">
                <Dialog.Close>
                  <Button
                    type="button"
                    variant="soft"
                    color="gray"
                    className="cursor-pointer"
                  >
                    Cancel
                  </Button>
                </Dialog.Close>
                <button
                  type="submit"
                  disabled={isAddingMember}
                  className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold text-white bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 disabled:opacity-50 cursor-pointer"
                >
                  <UserPlus className="w-3.5 h-3.5" aria-hidden="true" />
                  <span>{isAddingMember ? 'Adding...' : 'Add Member'}</span>
                </button>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Root>

        {/* Edit Member Dialog */}
        <Dialog.Root
          open={Boolean(editingMember)}
          onOpenChange={(open) => !open && setEditingMember(null)}
        >
          <Dialog.Content
            maxWidth="520px"
            className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
          >
            <Dialog.Title>Edit Member</Dialog.Title>
            <Dialog.Description size="2" mb="4">
              Update status and permissions for{' '}
              <strong>
                {editingMember?.email || editingMember?.user_id}
              </strong>
              .
            </Dialog.Description>
            {editingMember && (
              <form onSubmit={handleUpdateMember} className="space-y-4">
                {editMemberError && (
                  <div
                    role="status"
                    aria-live="polite"
                    className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
                  >
                    <AlertTriangle
                      className="w-4 h-4 shrink-0"
                      aria-hidden="true"
                    />
                    <span>{editMemberError}</span>
                  </div>
                )}

                <fieldset className="space-y-2">
                  <legend className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                    Status
                  </legend>
                  <div className="grid grid-cols-3 gap-2">
                    {(['active', 'invited', 'suspended'] as const).map(
                      (statusOption) => (
                        <label
                          key={statusOption}
                          className={`flex items-center gap-2 p-2.5 rounded-xl border text-xs capitalize cursor-pointer ${
                            editMemberStatus === statusOption
                              ? 'border-primary bg-primary/[0.05] text-foreground font-medium'
                              : 'border-border text-muted-foreground'
                          }`}
                        >
                          <input
                            type="radio"
                            name="edit_member_status"
                            value={statusOption}
                            checked={editMemberStatus === statusOption}
                            onChange={() => setEditMemberStatus(statusOption)}
                            className="accent-primary"
                          />
                          <span>{statusOption}</span>
                        </label>
                      )
                    )}
                  </div>
                </fieldset>

                <fieldset className="space-y-2">
                  <legend className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                    Scopes
                  </legend>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-48 overflow-y-auto p-2 rounded-xl border border-border/70 bg-muted/20">
                    {availableScopes.map((scope) => {
                      const canGrant = inspectedOrg
                        ? hasOrgScope(inspectedOrg.scopes, scope)
                        : false;
                      const checked =
                        editMemberScopes.includes(ORG_WILDCARD_SCOPE) ||
                        editMemberScopes.includes(scope);
                      return (
                        <label
                          key={scope}
                          className={`flex items-center gap-2 text-xs font-mono py-1 px-1.5 rounded ${
                            canGrant
                              ? 'cursor-pointer hover:bg-muted/50 text-foreground'
                              : 'opacity-40 cursor-not-allowed text-muted-foreground'
                          }`}
                        >
                          <input
                            type="checkbox"
                            disabled={!canGrant}
                            checked={checked}
                            onChange={() =>
                              toggleScopeSelection(
                                scope,
                                editMemberScopes,
                                setEditMemberScopes
                              )
                            }
                            className="accent-primary"
                          />
                          <span>{scope}</span>
                        </label>
                      );
                    })}
                  </div>
                </fieldset>

                <div className="flex justify-end gap-2 pt-2">
                  <Dialog.Close>
                    <Button
                      type="button"
                      variant="soft"
                      color="gray"
                      className="cursor-pointer"
                    >
                      Cancel
                    </Button>
                  </Dialog.Close>
                  <Button
                    type="submit"
                    disabled={isUpdatingMember}
                    className="cursor-pointer"
                  >
                    {isUpdatingMember ? 'Saving...' : 'Save Changes'}
                  </Button>
                </div>
              </form>
            )}
          </Dialog.Content>
        </Dialog.Root>

        {/* Remove Member Confirmation Dialog */}
        <Dialog.Root
          open={Boolean(removingMember)}
          onOpenChange={(open) => !open && setRemovingMember(null)}
        >
          <Dialog.Content
            maxWidth="440px"
            className="max-h-[calc(100dvh-2rem)] overflow-y-auto"
          >
            <Dialog.Title className="text-destructive">
              Remove Member
            </Dialog.Title>
            <Dialog.Description size="2" mb="4">
              Remove{' '}
              <strong>
                {removingMember?.email || removingMember?.user_id}
              </strong>{' '}
              from <strong>{inspectedOrg?.name}</strong>? Any organization API
              keys created by this member will be deactivated immediately.
            </Dialog.Description>
            {removeMemberError && (
              <div
                role="status"
                aria-live="polite"
                className="mb-3 p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs"
              >
                {removeMemberError}
              </div>
            )}
            <div className="flex justify-end gap-2 pt-2">
              <Dialog.Close>
                <Button
                  type="button"
                  variant="soft"
                  color="gray"
                  autoFocus
                  className="cursor-pointer"
                >
                  Cancel
                </Button>
              </Dialog.Close>
              <Button
                type="button"
                color="red"
                disabled={isRemovingMember}
                onClick={handleRemoveMember}
                className="cursor-pointer"
              >
                {isRemovingMember ? 'Removing...' : 'Remove Member'}
              </Button>
            </div>
          </Dialog.Content>
        </Dialog.Root>
      </div>
    </div>
  );
}

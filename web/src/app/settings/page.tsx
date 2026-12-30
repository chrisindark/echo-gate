'use client';

import { ApiKeysManager } from '@/components/api-keys-manager';
import { CookiePreferencesButton } from '@/components/cookie-consent-banner';
import { ProviderCredentialsManager } from '@/components/provider-credentials-manager';
import { useApiKey } from '@/context/api-key-context';
import { useAuth } from '@/context/auth-context';
import { API_ROOT } from '@/lib/api';
import { acceptOrgInvitation } from '@/lib/orgs-api';
import {
  Badge,
  Button,
  Card,
  Heading,
  Text,
  TextField,
} from '@radix-ui/themes';
import {
  AlertTriangle,
  ArrowRight,
  Building2,
  Check,
  ChevronDown,
  ChevronUp,
  Cookie,
  Copy,
  Eye,
  EyeOff,
  GaugeCircle,
  Key,
  KeyRound,
  Lock,
  LogIn,
  LogOut,
  MailCheck,
  RefreshCw,
  Save,
  Server,
  Shield,
  ShieldCheck,
  UserCheck,
  UserPlus,
  Trash2,
} from 'lucide-react';
import Link from 'next/link';
import React, { useId, useState } from 'react';

export default function SettingsPage() {
  const {
    user,
    accessToken,
    tenantId,
    organizations,
    pendingInvitations,
    activeOrganizationId,
    activeOrganization,
    setActiveOrganizationId,
    refreshOrganizations,
    pendingOrgProvisionError,
    dismissPendingOrgError,
    signOut,
    isConfigured,
    updatePassword,
  } = useAuth();
  const workspaceSelectId = useId();
  const [copiedUserId, setCopiedUserId] = useState(false);
  const [acceptingOrgId, setAcceptingOrgId] = useState<number | null>(null);
  const [orgActionError, setOrgActionError] = useState<string | null>(null);
  const {
    apiKey,
    setApiKey,
    adminKey,
    setAdminKey,
    quotaTenant,
    setQuotaTenant,
  } = useApiKey();

  const [inputKey, setInputKey] = useState(apiKey);
  const [inputAdminKey, setInputAdminKey] = useState(adminKey);
  const [inputQuotaTenant, setInputQuotaTenant] = useState(quotaTenant);
  const [showKey, setShowKey] = useState(false);
  const [showAdminKey, setShowAdminKey] = useState(false);
  const [copied, setCopied] = useState(false);
  const [saved, setSaved] = useState(false);
  const [showManualCredentials, setShowManualCredentials] = useState(!user);

  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwSuccess, setPwSuccess] = useState(false);
  const [pwSubmitting, setPwSubmitting] = useState(false);
  const [showNewPassword, setShowNewPassword] = useState(false);

  const handleSave = (e: React.FormEvent) => {
    e.preventDefault();
    setApiKey(inputKey.trim());
    setAdminKey(inputAdminKey.trim());
    setQuotaTenant(inputQuotaTenant.trim());
    setSaved(true);
    setTimeout(() => setSaved(false), 2500);
  };

  const handleCopy = () => {
    if (!inputKey) return;
    navigator.clipboard.writeText(inputKey);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!isConfigured) {
      setPwError('Supabase environment variables are not configured.');
      return;
    }
    if (newPassword.length < 8) {
      setPwError('New password must be at least 8 characters long.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setPwError('Passwords do not match.');
      return;
    }
    setPwError(null);
    setPwSubmitting(true);
    try {
      const { error: updateErr } = await updatePassword(newPassword);
      if (updateErr) {
        setPwError(updateErr.message);
      } else {
        setPwSuccess(true);
        setNewPassword('');
        setConfirmPassword('');
        setTimeout(() => setPwSuccess(false), 2500);
      }
    } finally {
      setPwSubmitting(false);
    }
  };

  return (
    <div className="flex-1 overflow-y-auto p-4 sm:p-6 md:p-10 bg-background">
      <div className="max-w-4xl mx-auto space-y-8">
        {/* Page Header */}
        <div className="border-b border-border/60 pb-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="p-2.5 rounded-xl bg-primary/10 text-primary border border-primary/20">
              <Key className="w-6 h-6" />
            </div>
            <div>
              <Heading size="7" className="tracking-tight">
                Gateway Settings
              </Heading>
              <Text color="gray" size="2" mt="1">
                Manage your credentials, self-service tenant API keys, and
                operator controls.
              </Text>
            </div>
          </div>

          {user && (
            <div className="flex items-center gap-3 bg-muted/40 p-2 px-3 rounded-xl border border-border max-w-full min-w-0">
              <div className="text-right text-xs min-w-0">
                <div className="font-medium text-foreground truncate max-w-[220px] sm:max-w-[280px]">
                  {user.email}
                </div>
                <div className="text-muted-foreground font-mono text-[11px] truncate max-w-[220px] sm:max-w-[280px]">
                  {activeOrganization ? activeOrganization.name : 'Personal'} ·{' '}
                  {tenantId}
                </div>
              </div>
              <Button
                size="1"
                variant="soft"
                color="gray"
                onClick={() => signOut()}
                title="Sign out"
              >
                <LogOut className="w-3.5 h-3.5" />
              </Button>
            </div>
          )}
        </div>

        {/* Supabase SaaS Logged-In User View */}
        {user ? (
          <>
            <Card size="3" className="p-6 border-border/80 space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Building2
                      className="w-4 h-4 text-primary"
                      aria-hidden="true"
                    />
                    <Heading size="4">Active Workspace &amp; Organizations</Heading>
                    <Badge
                      size="1"
                      color={activeOrganization ? 'blue' : 'gray'}
                      variant="surface"
                    >
                      {activeOrganization
                        ? activeOrganization.name
                        : 'Personal Tenant'}
                    </Badge>
                  </div>
                  <Text size="2" color="gray" as="p">
                    Switch workspaces to manage personal or organization API
                    keys and BYOK provider credentials, or invite teammates.
                  </Text>
                </div>

                <Link
                  href="/orgs"
                  className="inline-flex items-center gap-1.5 rounded-xl border border-border bg-card hover:bg-muted px-3.5 py-2 text-xs font-semibold text-foreground shrink-0"
                >
                  <Building2
                    className="w-3.5 h-3.5 text-primary"
                    aria-hidden="true"
                  />
                  <span>Manage Organizations</span>
                  <ArrowRight className="w-3.5 h-3.5" aria-hidden="true" />
                </Link>
              </div>

              {pendingOrgProvisionError && (
                <div
                  role="status"
                  aria-live="polite"
                  className="p-3 rounded-lg bg-warning-surface border border-warning-border text-warning text-xs flex items-center justify-between gap-3"
                >
                  <div className="flex items-center gap-2">
                    <AlertTriangle
                      className="w-4 h-4 shrink-0"
                      aria-hidden="true"
                    />
                    <span>{pendingOrgProvisionError}</span>
                  </div>
                  <button
                    type="button"
                    onClick={dismissPendingOrgError}
                    className="underline cursor-pointer shrink-0"
                  >
                    Dismiss
                  </button>
                </div>
              )}

              {orgActionError && (
                <div
                  role="status"
                  aria-live="polite"
                  className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs flex items-center gap-2"
                >
                  <AlertTriangle
                    className="w-4 h-4 shrink-0"
                    aria-hidden="true"
                  />
                  <span>{orgActionError}</span>
                </div>
              )}

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-end">
                <div className="space-y-1.5">
                  <label
                    htmlFor={workspaceSelectId}
                    className="block text-xs font-semibold uppercase tracking-wider text-muted-foreground"
                  >
                    Workspace Scope
                  </label>
                  <div className="relative">
                    <select
                      id={workspaceSelectId}
                      value={
                        activeOrganizationId !== null
                          ? String(activeOrganizationId)
                          : ''
                      }
                      onChange={(e) => {
                        const raw = e.target.value;
                        setActiveOrganizationId(
                          raw ? Number.parseInt(raw, 10) : null
                        );
                      }}
                      className="w-full min-h-10 appearance-none rounded-xl border border-border bg-background/60 pl-3 pr-8 py-2 text-xs font-medium text-foreground focus-visible:outline-2 focus-visible:outline-primary cursor-pointer"
                    >
                      <option value="">
                        Personal Tenant (usr_{user.id})
                      </option>
                      {organizations.map((org) => (
                        <option key={org.id} value={String(org.id)}>
                          {org.name} ({org.tenant_id})
                        </option>
                      ))}
                    </select>
                    <ChevronDown
                      className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground"
                      aria-hidden="true"
                    />
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2 rounded-xl border border-border bg-muted/30 px-3 py-2">
                  <div className="min-w-0">
                    <div className="text-[11px] text-muted-foreground">
                      Your Supabase User ID (for org invites)
                    </div>
                    <code className="font-mono text-xs text-foreground truncate block">
                      {user.id}
                    </code>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard.writeText(user.id);
                      setCopiedUserId(true);
                      setTimeout(() => setCopiedUserId(false), 2000);
                    }}
                    className="inline-flex items-center gap-1 rounded-lg border border-border bg-card hover:bg-muted px-2.5 py-1.5 text-xs font-medium text-foreground cursor-pointer shrink-0"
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
                        <span>Copy ID</span>
                      </>
                    )}
                  </button>
                </div>
              </div>

              {pendingInvitations.length > 0 && (
                <div className="p-3.5 rounded-xl border border-warning-border bg-warning-surface/40 space-y-2.5">
                  <div className="flex items-center gap-2 text-xs font-semibold text-warning">
                    <MailCheck className="w-4 h-4 shrink-0" aria-hidden="true" />
                    <span>
                      You have {pendingInvitations.length} pending organization
                      invitation{pendingInvitations.length > 1 ? 's' : ''}
                    </span>
                  </div>
                  <div className="space-y-2">
                    {pendingInvitations.map((invite) => (
                      <div
                        key={invite.id}
                        className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 rounded-lg border border-border bg-card px-3 py-2 text-xs"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold text-foreground">
                            {invite.name}
                          </span>
                          <span className="font-mono text-[11px] text-muted-foreground">
                            {invite.scopes.join(', ')}
                          </span>
                        </div>
                        <button
                          type="button"
                          disabled={acceptingOrgId === invite.id || !accessToken}
                          onClick={async () => {
                            if (!accessToken) return;
                            setAcceptingOrgId(invite.id);
                            setOrgActionError(null);
                            try {
                              await acceptOrgInvitation(accessToken, invite.id);
                              await refreshOrganizations();
                              setActiveOrganizationId(invite.id);
                            } catch (err: unknown) {
                              setOrgActionError(
                                err instanceof Error
                                  ? err.message
                                  : 'Failed to accept invitation.'
                              );
                            } finally {
                              setAcceptingOrgId(null);
                            }
                          }}
                          className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-primary-foreground hover:opacity-90 disabled:opacity-50 cursor-pointer shrink-0"
                        >
                          <UserCheck
                            className="w-3.5 h-3.5"
                            aria-hidden="true"
                          />
                          <span>
                            {acceptingOrgId === invite.id
                              ? 'Accepting...'
                              : 'Accept & Switch'}
                          </span>
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </Card>

            <Card size="3" className="p-6 border-border/80 space-y-4">
              <div className="flex items-center gap-2">
                <Lock className="w-4 h-4 text-primary" />
                <Heading size="4">Change Password</Heading>
              </div>
              {pwSuccess ? (
                <Text size="2" color="green">
                  Password updated successfully.
                </Text>
              ) : (
                <form onSubmit={handleChangePassword} className="space-y-3">
                  {pwError && (
                    <div className="p-3 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs">
                      {pwError}
                    </div>
                  )}
                  <TextField.Root
                    type={showNewPassword ? 'text' : 'password'}
                    placeholder="New password (min 8 chars)"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                  >
                    <TextField.Slot side="right">
                      <button
                        type="button"
                        onClick={() => setShowNewPassword((v) => !v)}
                        className="text-muted-foreground"
                      >
                        {showNewPassword ? (
                          <EyeOff className="w-4 h-4" />
                        ) : (
                          <Eye className="w-4 h-4" />
                        )}
                      </button>
                    </TextField.Slot>
                  </TextField.Root>
                  <TextField.Root
                    type="password"
                    placeholder="Confirm new password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                  />
                  <Button type="submit" disabled={pwSubmitting}>
                    {pwSubmitting ? 'Updating...' : 'Update Password'}
                  </Button>
                </form>
              )}
            </Card>
            <ApiKeysManager key={`keys-${activeOrganizationId ?? 'personal'}`} />
            <ProviderCredentialsManager
              key={`byok-${activeOrganizationId ?? 'personal'}`}
            />
          </>
        ) : isConfigured ? (
          <div className="relative overflow-hidden rounded-2xl border border-border/80 bg-gradient-to-br from-card via-card to-primary/[0.04] p-6 sm:p-7 shadow-xs space-y-6">
            {/* Ambient decorative background glow */}
            <div
              className="pointer-events-none absolute -top-24 -right-24 h-64 w-64 rounded-full bg-primary/10 blur-3xl opacity-70"
              aria-hidden="true"
            />

            <div className="relative flex flex-col lg:flex-row lg:items-center justify-between gap-5">
              <div className="flex items-start gap-4">
                <div className="p-3 rounded-2xl bg-primary/10 text-primary border border-primary/20 shadow-xs shrink-0 flex items-center justify-center">
                  <Building2 className="w-5 h-5 text-primary" />
                </div>
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <Heading
                      size="4"
                      className="tracking-tight font-semibold text-foreground"
                    >
                      Production Tenant Management
                    </Heading>
                    <Badge
                      color="blue"
                      variant="surface"
                      size="1"
                      className="font-mono text-[10px] tracking-wider uppercase"
                    >
                      Cloud SaaS
                    </Badge>
                    <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-success-surface text-success border border-success-border">
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
                      Automated Isolation
                    </span>
                  </div>
                  <Text
                    size="2"
                    color="gray"
                    className="leading-relaxed max-w-2xl"
                  >
                    Authenticate to automatically provision an isolated personal
                    tenant, generate cryptographically hashed API keys with
                    one-click copy, and manage zero-downtime key rotations with
                    automated grace periods.
                  </Text>
                </div>
              </div>

              {/* Aesthetic Action Buttons */}
              <div className="flex flex-wrap items-center gap-3 shrink-0 sm:self-start lg:self-center">
                <Link href="/login" className="group shrink-0">
                  <button
                    type="button"
                    className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-white whitespace-nowrap bg-gradient-to-r from-blue-600 via-indigo-600 to-blue-500 hover:from-blue-500 hover:to-indigo-500 shadow-md shadow-blue-500/25 hover:shadow-lg hover:shadow-blue-500/35 active:scale-[0.98] transition-all duration-200 cursor-pointer"
                  >
                    <LogIn className="w-4 h-4 shrink-0" />
                    <span>Sign in</span>
                    <ArrowRight className="w-3.5 h-3.5 transition-transform duration-200 group-hover:translate-x-0.5 shrink-0" />
                  </button>
                </Link>
                <Link href="/signup" className="group shrink-0">
                  <button
                    type="button"
                    className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-foreground whitespace-nowrap bg-card hover:bg-muted/80 border border-border/90 hover:border-primary/40 shadow-xs hover:shadow-sm active:scale-[0.98] transition-all duration-200 cursor-pointer"
                  >
                    <UserPlus className="w-4 h-4 text-primary shrink-0" />
                    <span>Create Account</span>
                  </button>
                </Link>
              </div>
            </div>

            {/* Feature Highlights Grid */}
            <div className="relative grid grid-cols-1 md:grid-cols-3 gap-3 pt-4 border-t border-border/50">
              <div className="flex items-start gap-3 p-3.5 rounded-xl bg-muted/30 border border-border/50 text-xs transition-colors hover:bg-muted/40">
                <div className="p-1.5 rounded-lg bg-success-surface text-success shrink-0">
                  <ShieldCheck className="w-4 h-4" />
                </div>
                <div className="space-y-0.5 min-w-0">
                  <div className="font-medium text-foreground">
                    Postgres RLS Isolation
                  </div>
                  <div className="text-[11px] text-muted-foreground leading-snug">
                    Strict tenant schema isolation for traces, semantic cache,
                    and quota rules.
                  </div>
                </div>
              </div>

              <div className="flex items-start gap-3 p-3.5 rounded-xl bg-muted/30 border border-border/50 text-xs transition-colors hover:bg-muted/40">
                <div className="p-1.5 rounded-lg bg-info-surface text-info shrink-0">
                  <KeyRound className="w-4 h-4" />
                </div>
                <div className="space-y-0.5 min-w-0">
                  <div className="font-medium text-foreground">
                    Instant Scoped API Keys
                  </div>
                  <div className="text-[11px] text-muted-foreground leading-snug">
                    Generate{' '}
                    <code className="font-mono text-[10px] bg-muted/60 px-1 py-0.5 rounded">
                      eg_...
                    </code>{' '}
                    keys with one-click clipboard copy and auto-activation.
                  </div>
                </div>
              </div>

              <div className="flex items-start gap-3 p-3.5 rounded-xl bg-muted/30 border border-border/50 text-xs transition-colors hover:bg-muted/40">
                <div className="p-1.5 rounded-lg bg-violet-surface text-violet shrink-0">
                  <RefreshCw className="w-4 h-4" />
                </div>
                <div className="space-y-0.5 min-w-0">
                  <div className="font-medium text-foreground">
                    Zero-Downtime Rotation
                  </div>
                  <div className="text-[11px] text-muted-foreground leading-snug">
                    Seamless credential rotation with 24h dual-validity grace
                    periods for client SDKs.
                  </div>
                </div>
              </div>
            </div>
          </div>
        ) : (
          <div className="relative overflow-hidden rounded-2xl border border-border/80 bg-gradient-to-br from-card via-card to-amber-500/[0.03] p-6 shadow-xs">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div className="flex items-start gap-4">
                <div className="p-3 rounded-2xl bg-warning-surface text-warning border border-warning-border shadow-xs shrink-0 flex items-center justify-center">
                  <Building2 className="w-5 h-5" />
                </div>
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Heading
                      size="4"
                      className="tracking-tight font-semibold text-foreground"
                    >
                      Production Tenant Management
                    </Heading>
                    <Badge color="amber" variant="surface" size="1">
                      Local / Standalone Mode
                    </Badge>
                  </div>
                  <Text size="2" color="gray" className="leading-relaxed">
                    Cloud multi-tenant authentication is optional. To enable
                    self-service signups and personal tenant keys, provide{' '}
                    <code className="font-mono text-xs bg-muted/60 px-1 py-0.5 rounded">
                      NEXT_PUBLIC_SUPABASE_URL
                    </code>{' '}
                    in your environment, or continue using the manual browser
                    authentication below.
                  </Text>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Credentials Form Card */}
        <div className="space-y-4">
          {user && (
            <div className="flex items-center justify-between">
              <Text size="2" weight="medium" color="gray">
                Manual & Operator Credentials
              </Text>
              <Button
                variant="ghost"
                size="1"
                color="gray"
                onClick={() => setShowManualCredentials(!showManualCredentials)}
              >
                {showManualCredentials ? (
                  <>
                    Hide Details <ChevronUp className="w-3.5 h-3.5 ml-1" />
                  </>
                ) : (
                  <>
                    Show Details <ChevronDown className="w-3.5 h-3.5 ml-1" />
                  </>
                )}
              </Button>
            </div>
          )}

          {(!user || showManualCredentials) && (
            <form onSubmit={handleSave} className="space-y-6">
              <Card size="3" className="p-6 border-border/80 space-y-6">
                <div className="flex items-center justify-between pb-4 border-b border-border/50">
                  <div className="flex items-center gap-2">
                    <Shield className="w-5 h-5 text-success" />
                    <Heading size="4">Browser Authentication</Heading>
                  </div>
                  <Badge
                    color={inputKey ? 'green' : 'amber'}
                    variant="soft"
                    size="2"
                  >
                    {inputKey ? 'API Key Active' : 'Anonymous'}
                  </Badge>
                </div>

                <div className="space-y-5">
                  {/* API Key */}
                  <div className="space-y-1.5">
                    <label className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex flex-wrap items-center justify-between gap-1">
                      <span className="flex items-center gap-1.5">
                        <Lock className="w-3.5 h-3.5" /> Active API Key
                        (X-API-Key)
                      </span>
                      <span className="text-[11px] text-muted-foreground font-normal">
                        Stored in browser localStorage
                      </span>
                    </label>
                    <div className="flex items-center gap-2">
                      <TextField.Root
                        type={showKey ? 'text' : 'password'}
                        value={inputKey}
                        onChange={(e) => setInputKey(e.target.value)}
                        placeholder="eg_..."
                        className="font-mono text-sm flex-1"
                      >
                        <TextField.Slot side="right">
                          <button
                            type="button"
                            onClick={() => setShowKey(!showKey)}
                            className="text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                            title={showKey ? 'Hide key' : 'Show key'}
                            aria-label={showKey ? 'Hide key' : 'Show key'}
                          >
                            {showKey ? (
                              <EyeOff className="w-4 h-4" />
                            ) : (
                              <Eye className="w-4 h-4" />
                            )}
                          </button>
                        </TextField.Slot>
                      </TextField.Root>
                      <Button
                        type="button"
                        variant="soft"
                        color="gray"
                        onClick={handleCopy}
                        disabled={!inputKey}
                        title="Copy to clipboard"
                      >
                        {copied ? (
                          <Check className="w-4 h-4 text-success" />
                        ) : (
                          <Copy className="w-4 h-4" />
                        )}
                      </Button>
                    </div>
                    <Text size="1" color="gray">
                      Used by the Playground, Traces, and Analytics pages to
                      scope queries to your tenant.
                    </Text>
                  </div>

                  {/* Admin API Key */}
                  <div className="space-y-1.5">
                    <label className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex flex-wrap items-center justify-between gap-1">
                      <span className="flex items-center gap-1.5">
                        <Shield className="w-3.5 h-3.5" /> Operator Admin Key
                        (X-Admin-Key)
                      </span>
                      <span className="text-[11px] text-muted-foreground font-normal">
                        Required for the Quota & Cache Admin pages
                      </span>
                    </label>
                    <TextField.Root
                      type={showAdminKey ? 'text' : 'password'}
                      value={inputAdminKey}
                      onChange={(e) => setInputAdminKey(e.target.value)}
                      placeholder="ega_..."
                      className="font-mono text-sm w-full"
                    >
                      <TextField.Slot side="right">
                        <button
                          type="button"
                          onClick={() => setShowAdminKey(!showAdminKey)}
                          className="text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
                          title={showAdminKey ? 'Hide key' : 'Show key'}
                          aria-label={showAdminKey ? 'Hide key' : 'Show key'}
                        >
                          {showAdminKey ? (
                            <EyeOff className="w-4 h-4" />
                          ) : (
                            <Eye className="w-4 h-4" />
                          )}
                        </button>
                      </TextField.Slot>
                    </TextField.Root>
                    <Text size="1" color="gray">
                      Cross-tenant operator credential created on the gateway
                      host with{' '}
                      <code className="font-mono bg-muted/60 px-1 py-0.5 rounded">
                        python -m app.scripts.create_admin_key create
                      </code>
                      .
                    </Text>
                  </div>

                  {/* Default tenant for admin quota rules */}
                  <div className="space-y-1.5 pt-2">
                    <label className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center justify-between">
                      <span className="flex items-center gap-1.5">
                        <GaugeCircle className="w-3.5 h-3.5" /> Default Quota
                        Rule Tenant
                      </span>
                      <span className="text-[11px] text-muted-foreground font-normal">
                        Quota page only
                      </span>
                    </label>
                    <TextField.Root
                      type="text"
                      value={inputQuotaTenant}
                      onChange={(e) => setInputQuotaTenant(e.target.value)}
                      placeholder="e.g. acme"
                      className="font-mono text-sm"
                    />
                  </div>
                </div>

                {/* Actions */}
                <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-4 border-t border-border/50">
                  <div className="text-xs text-muted-foreground flex items-center gap-2 min-w-0">
                    <Server className="w-4 h-4 shrink-0" />
                    <span className="break-all">
                      Gateway Backend: {API_ROOT}
                    </span>
                  </div>
                  <div className="flex flex-col sm:flex-row gap-2 w-full sm:w-auto">
                    <button
                      type="button"
                      onClick={() => {
                        try {
                          localStorage.removeItem('echo_gate_api_key');
                          localStorage.removeItem('echo_gate_admin_key');
                          localStorage.removeItem('echo_gate_quota_tenant');
                        } catch {
                          // ignore
                        }
                        setApiKey('');
                        setAdminKey('');
                        setQuotaTenant('');
                        setInputKey('');
                        setInputAdminKey('');
                        setInputQuotaTenant('');
                      }}
                      className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-semibold whitespace-nowrap border border-destructive/30 text-destructive hover:bg-destructive/10 transition-all active:scale-[0.98] cursor-pointer w-full sm:w-auto"
                    >
                      <Trash2 className="w-4 h-4" />
                      <span>Clear Browser Credentials</span>
                    </button>
                    <button
                      type="submit"
                      className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-white whitespace-nowrap bg-gradient-to-r from-blue-600 via-indigo-600 to-blue-500 hover:from-blue-500 hover:to-indigo-500 shadow-md shadow-blue-500/20 hover:shadow-lg hover:shadow-blue-500/30 active:scale-[0.98] transition-all duration-200 cursor-pointer w-full sm:w-auto"
                    >
                      {saved ? (
                        <>
                          <Check className="w-4 h-4 text-success" />
                          <span>Saved Successfully</span>
                        </>
                      ) : (
                        <>
                          <Save className="w-4 h-4" />
                          <span>Save Credentials</span>
                        </>
                      )}
                    </button>
                  </div>
                </div>
              </Card>
            </form>
          )}
        </div>

        {/* Helpful Info Card */}
        <Card size="2" className="p-5 bg-muted/20 border-border/60">
          <Heading size="3" className="mb-2">
            How Multi-Tenancy & Keys Work
          </Heading>
          <div className="space-y-2 text-xs text-muted-foreground leading-relaxed">
            <p>
              • <strong>One-Time Key Generation:</strong> Plaintext keys are
              returned exactly once upon creation. Only cryptographic SHA-256
              hashes are saved in the database.
            </p>
            <p>
              • <strong>Row-Level Security (RLS):</strong> The gateway verifies
              your key and binds the active tenant context{' '}
              <code className="text-foreground font-mono bg-muted/60 px-1 py-0.5 rounded">
                app.current_tenant
              </code>
              . Cache entries, traces, and metrics remain isolated per tenant.
            </p>
          </div>
        </Card>

        {/* Privacy & Cookie Preferences Card */}
        <Card size="2" className="p-5 bg-muted/20 border-border/60">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div className="space-y-1">
              <Heading size="3" className="flex items-center gap-2">
                <Cookie className="w-4 h-4 text-primary" aria-hidden="true" />
                <span>Privacy &amp; Cookie Preferences</span>
              </Heading>
              <Text size="1" color="gray">
                Review what Echo Gate stores in your browser and change your
                opt-in choice for Vercel Web Analytics and Speed Insights.
              </Text>
            </div>
            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <Link
                href="/privacy"
                className="inline-flex items-center justify-center rounded-lg border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors"
              >
                Privacy Policy
              </Link>
              <CookiePreferencesButton className="inline-flex items-center justify-center rounded-lg border border-primary/30 bg-primary/10 px-3 py-1.5 text-xs font-medium text-primary hover:bg-primary/15 transition-colors">
                Manage Cookies
              </CookiePreferencesButton>
            </div>
          </div>
        </Card>
      </div>
    </div>
  );
}

'use client';

import { useAuth } from '@/context/auth-context';
import { hasOrgScope } from '@/lib/orgs-api';
import {
  ProviderCredentialResponse,
  createProviderCredential,
  listProviderCredentials,
  revokeProviderCredential,
} from '@/lib/user-api';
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
  Check,
  Copy,
  KeyRound,
  Plus,
  RefreshCw,
  Server,
  Trash2,
} from 'lucide-react';
import React, { useEffect, useState } from 'react';

export function ProviderCredentialsManager() {
  const {
    accessToken,
    tenantId,
    activeOrganizationId,
    activeOrganization,
  } = useAuth();

  const canReadByok =
    !activeOrganization || hasOrgScope(activeOrganization.scopes, 'byok:read');
  const canWriteByok =
    !activeOrganization || hasOrgScope(activeOrganization.scopes, 'byok:write');

  const [credentials, setCredentials] = useState<
    ProviderCredentialResponse[]
  >([]);
  const [isLoading, setIsLoading] = useState<boolean>(() =>
    Boolean(accessToken && canReadByok)
  );
  const [error, setError] = useState<string | null>(null);

  // Create credential dialog state
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [provider, setProvider] = useState('');
  const [label, setLabel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [isCreating, setIsCreating] = useState(false);

  // One-time plaintext display state. The secret is kept only here in
  // component state; it is never written to any browser persistence and is
  // discarded as soon as the dialog is dismissed.
  const [revealedSecret, setRevealedSecret] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const refreshCredentials = async () => {
    if (!accessToken || !canReadByok) return;
    setIsLoading(true);
    setError(null);
    try {
      const data = await listProviderCredentials(
        accessToken,
        activeOrganizationId
      );
      setCredentials(data);
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : 'Failed to fetch provider credentials.'
      );
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    if (!accessToken || !canReadByok) {
      return;
    }
    let isMounted = true;
    listProviderCredentials(accessToken, activeOrganizationId)
      .then((data) => {
        if (isMounted) {
          setCredentials(data);
          setError(null);
          setIsLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (isMounted) {
          setError(
            err instanceof Error
              ? err.message
              : 'Failed to fetch provider credentials.'
          );
          setIsLoading(false);
        }
      });

    return () => {
      isMounted = false;
    };
  }, [accessToken, activeOrganizationId, canReadByok]);

  const handleCreateCredential = async (e: React.FormEvent) => {
    e.preventDefault();
    if (
      !accessToken ||
      !canWriteByok ||
      !provider.trim() ||
      !label.trim() ||
      !apiKey.trim()
    ) {
      return;
    }

    setIsCreating(true);
    setError(null);
    try {
      await createProviderCredential(
        accessToken,
        {
          provider: provider.trim(),
          label: label.trim(),
          api_key: apiKey.trim(),
        },
        activeOrganizationId
      );
      // Show the entered secret exactly once, then drop it from the form.
      setRevealedSecret(apiKey.trim());
      setCopied(false);
      setIsCreateOpen(false);
      setProvider('');
      setLabel('');
      setApiKey('');
      await refreshCredentials();
    } catch (err: unknown) {
      setError(
        err instanceof Error
          ? err.message
          : 'Failed to store provider credential.'
      );
    } finally {
      setIsCreating(false);
    }
  };

  const handleDismissReveal = () => {
    setRevealedSecret(null);
    setCopied(false);
  };

  const handleRevokeCredential = async (credentialId: number) => {
    if (!accessToken || !canWriteByok) return;
    if (
      !confirm(
        'Are you sure you want to revoke this provider credential? Requests using it will immediately fall back to platform credentials.'
      )
    ) {
      return;
    }

    try {
      await revokeProviderCredential(
        accessToken,
        credentialId,
        activeOrganizationId
      );
      await refreshCredentials();
    } catch (err: unknown) {
      alert(
        err instanceof Error
          ? err.message
          : 'Failed to revoke provider credential.'
      );
    }
  };

  const handleCopyRevealedSecret = () => {
    if (!revealedSecret) return;
    navigator.clipboard.writeText(revealedSecret);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const formatDate = (isoString?: string | null) => {
    if (!isoString) return '—';
    try {
      return new Date(isoString).toLocaleDateString(undefined, {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch {
      return isoString;
    }
  };

  return (
    <Card
      size="3"
      className="relative overflow-hidden p-4 sm:p-7 border-border/80 bg-gradient-to-br from-card via-card to-primary/[0.03] space-y-6 shadow-xs"
    >
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-5 border-b border-border/50">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="p-2 rounded-xl bg-primary/10 text-primary border border-primary/20 shrink-0">
              <Server className="w-5 h-5" />
            </div>
            <Heading
              size="4"
              className="tracking-tight font-semibold text-foreground"
            >
              {activeOrganization
                ? `${activeOrganization.name} Provider Keys (BYOK)`
                : 'Bring Your Own Provider Keys'}
            </Heading>
            <Badge
              color="blue"
              variant="surface"
              size="1"
              className="font-mono text-[10px] tracking-wide"
            >
              {tenantId || 'Personal Tenant'}
            </Badge>
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-success-surface text-success border border-success-border">
              <span className="w-1.5 h-1.5 rounded-full bg-success animate-pulse" />
              Encrypted
            </span>
          </div>
          <Text size="2" color="gray" className="leading-relaxed">
            Store your own upstream provider keys for this tenant. Secrets are
            encrypted at rest and never shown again after creation.
          </Text>
        </div>

        {canWriteByok && (
          <Dialog.Root open={isCreateOpen} onOpenChange={setIsCreateOpen}>
            <Dialog.Trigger>
              <button
                type="button"
                className="inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-xs sm:text-sm font-semibold text-primary bg-primary/10 hover:bg-primary/15 border border-primary/20 whitespace-nowrap transition-all active:scale-[0.98] cursor-pointer shrink-0"
              >
                <Plus className="w-4 h-4 shrink-0" />
                <span>Add Provider Key</span>
              </button>
            </Dialog.Trigger>

          <Dialog.Content maxWidth="450px" className="max-h-[calc(100dvh-2rem)] overflow-y-auto">
            <Dialog.Title>Add Provider Key</Dialog.Title>
            <Dialog.Description size="2" mb="4">
              Paste an API key from your provider. It is encrypted at rest and
              only its last four characters are kept as metadata.
            </Dialog.Description>

            <form onSubmit={handleCreateCredential} className="space-y-4">
              <label className="block space-y-1.5">
                <Text size="2" weight="medium">
                  Provider
                </Text>
                <TextField.Root
                  required
                  autoFocus
                  placeholder="e.g. openai, gemini, claude, groq"
                  value={provider}
                  onChange={(e) => setProvider(e.target.value)}
                />
              </label>
              <label className="block space-y-1.5">
                <Text size="2" weight="medium">
                  Label
                </Text>
                <TextField.Root
                  required
                  placeholder="A recognizable name, e.g. Production OpenAI"
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                />
              </label>
              <label className="block space-y-1.5">
                <Text size="2" weight="medium">
                  API Key
                </Text>
                <TextField.Root
                  required
                  type="password"
                  autoComplete="off"
                  placeholder="Paste the provider API key"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                />
              </label>

              <div className="flex justify-end gap-3 pt-2">
                <Dialog.Close>
                  <Button
                    variant="soft"
                    color="gray"
                    className="cursor-pointer"
                  >
                    Cancel
                  </Button>
                </Dialog.Close>
                <Button
                  type="submit"
                  disabled={
                    isCreating ||
                    !provider.trim() ||
                    !label.trim() ||
                    !apiKey.trim()
                  }
                  className="cursor-pointer"
                >
                  {isCreating ? 'Storing...' : 'Store Key'}
                </Button>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Root>
        )}
      </div>

      {!canReadByok && (
        <div className="p-4 rounded-xl border border-border bg-muted/30 text-xs text-muted-foreground">
          Your membership in <strong>{activeOrganization?.name}</strong> does
          not include the <code className="font-mono">byok:read</code> scope.
        </div>
      )}

      {error && (
        <div className="p-3.5 rounded-lg bg-destructive/10 border border-destructive/20 text-destructive text-xs space-y-1.5">
          <div className="flex items-center gap-2 font-medium">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
        </div>
      )}

      {/* Credentials List Table */}
      {canReadByok && (
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs border-collapse">
          <thead>
            <tr className="border-b border-border/60 text-muted-foreground uppercase tracking-wider text-[11px]">
              <th className="py-2.5 px-3">Provider</th>
              <th className="py-2.5 px-3">Label</th>
              <th className="py-2.5 px-3">Key</th>
              <th className="py-2.5 px-3">Status</th>
              <th className="py-2.5 px-3">Created</th>
              <th className="py-2.5 px-3">Last Used</th>
              <th className="py-2.5 px-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/40 font-mono">
            {credentials.length === 0 ? (
              <tr>
                <td
                  colSpan={7}
                  className="py-10 text-center text-muted-foreground font-sans"
                >
                  {isLoading ? (
                    <div className="flex items-center justify-center gap-2 text-xs">
                      <RefreshCw className="w-4 h-4 animate-spin text-primary" />
                      <span>Loading provider credentials...</span>
                    </div>
                  ) : (
                    <div className="space-y-3 py-2">
                      <div className="w-10 h-10 rounded-xl bg-primary/10 text-primary border border-primary/20 flex items-center justify-center mx-auto">
                        <KeyRound className="w-5 h-5" />
                      </div>
                      <p className="text-xs text-muted-foreground">
                        No provider credentials stored for this tenant yet.
                      </p>
                      {canWriteByok && (
                        <button
                          type="button"
                          onClick={() => setIsCreateOpen(true)}
                          className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold text-primary bg-primary/10 hover:bg-primary/15 border border-primary/20 transition-all active:scale-[0.98] cursor-pointer"
                        >
                          <Plus className="w-3.5 h-3.5" />
                          <span>Add your first provider key</span>
                        </button>
                      )}
                    </div>
                  )}
                </td>
              </tr>
            ) : (
              credentials.map((credential) => (
                <tr
                  key={credential.id}
                  className="hover:bg-muted/30 transition-colors"
                >
                  <td className="py-3 px-3 font-medium text-foreground">
                    {credential.provider}
                  </td>
                  <td className="py-3 px-3 font-sans text-foreground">
                    {credential.label}
                  </td>
                  <td className="py-3 px-3 text-muted-foreground">
                    <code className="select-all">••••{credential.key_suffix}</code>
                  </td>
                  <td className="py-3 px-3">
                    {credential.is_active ? (
                      <Badge size="1" color="green" variant="soft">
                        Active
                      </Badge>
                    ) : (
                      <Badge size="1" color="gray" variant="soft">
                        Revoked
                      </Badge>
                    )}
                  </td>
                  <td className="py-3 px-3 text-muted-foreground font-sans">
                    {formatDate(credential.created_at)}
                  </td>
                  <td className="py-3 px-3 text-muted-foreground font-sans">
                    {formatDate(credential.last_used_at)}
                  </td>
                  <td className="py-3 px-3 text-right font-sans">
                    {credential.is_active && canWriteByok && (
                      <button
                        type="button"
                        onClick={() => handleRevokeCredential(credential.id)}
                        title="Revoke Credential"
                        className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-destructive/20 bg-destructive/5 hover:bg-destructive/15 text-destructive text-xs font-medium transition-all shadow-2xs active:scale-[0.97] cursor-pointer"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                        <span className="hidden sm:inline">Revoke</span>
                      </button>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      )}

      {/* One-Time Secret Reveal Modal */}
      <Dialog.Root
        open={Boolean(revealedSecret)}
        onOpenChange={(open) => !open && handleDismissReveal()}
      >
        <Dialog.Content maxWidth="520px" className="max-h-[calc(100dvh-2rem)] overflow-y-auto">
          <div className="flex items-center gap-2 mb-2 text-success">
            <KeyRound className="w-5 h-5" />
            <Dialog.Title>Provider Key Stored</Dialog.Title>
          </div>
          <Dialog.Description size="2" mb="4">
            Copy this key now. For your security,{' '}
            <strong>it will never be displayed again</strong>.
          </Dialog.Description>

          {revealedSecret && (
            <div className="space-y-4">
              <div className="p-3 bg-muted/60 border border-border rounded-lg flex items-center justify-between gap-2">
                <code className="text-xs font-mono break-all text-success select-all">
                  {revealedSecret}
                </code>
                <button
                  type="button"
                  onClick={handleCopyRevealedSecret}
                  className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold text-primary bg-primary/10 hover:bg-primary/15 border border-primary/20 transition-all active:scale-[0.98] cursor-pointer shrink-0"
                >
                  {copied ? (
                    <>
                      <Check className="w-3.5 h-3.5" />
                      <span>Copied</span>
                    </>
                  ) : (
                    <>
                      <Copy className="w-3.5 h-3.5" />
                      <span>Copy Key</span>
                    </>
                  )}
                </button>
              </div>

              <div className="p-3 rounded-lg bg-warning-surface border border-warning-border text-warning text-xs flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 text-warning shrink-0 mt-0.5" />
                <span>
                  Store this key safely in your environment variables. If you
                  lose it, you must add a replacement.
                </span>
              </div>

              <div className="flex justify-end pt-2">
                <Dialog.Close>
                  <Button
                    variant="solid"
                    color="gray"
                    className="cursor-pointer"
                  >
                    Done
                  </Button>
                </Dialog.Close>
              </div>
            </div>
          )}
        </Dialog.Content>
      </Dialog.Root>
    </Card>
  );
}

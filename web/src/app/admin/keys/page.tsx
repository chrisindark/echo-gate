'use client';

import { useApiKey } from '@/context/api-key-context';
import { cn } from '@/lib/utils';
import {
  Badge,
  Button,
  Card,
  Heading,
  Text,
  TextField,
} from '@radix-ui/themes';
import {
  Activity,
  AlertCircle,
  BarChart3,
  Check,
  Clock,
  Copy,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
  User,
  X,
  Zap,
} from 'lucide-react';
import Link from 'next/link';
import { API_ROOT } from '@/lib/api';
import { useCallback, useEffect, useState } from 'react';

const API_BASE = `${API_ROOT}/api/v1/admin/api-keys`;

interface ApiKeyRecord {
  id: number;
  name: string;
  key_prefix: string;
  tenant_id: string;
  user_id: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

interface ApiKeyCreatedPayload extends ApiKeyRecord {
  api_key: string;
}

interface ApiKeyListResponse {
  response: ApiKeyRecord[];
}

interface ApiKeyCreateForm {
  name: string;
  tenant_id: string;
  user_id: string;
}

type UsageRange = '1d' | '7d' | '30d';

const USAGE_RANGES: Array<{ value: UsageRange; label: string }> = [
  { value: '1d', label: '24h' },
  { value: '7d', label: '7d' },
  { value: '30d', label: '30d' },
];

interface TenantUsageSummaryItem {
  tenant_id: string;
  requests: number;
  total_cost: number;
  total_tokens: number;
  avg_latency_ms: number;
  cache_hits: number;
  cache_hit_rate: number;
  active_keys: number;
  total_keys: number;
  last_request_at: string | null;
}

interface TenantUsageSummaryResponse {
  time_range: string | null;
  tenants: TenantUsageSummaryItem[];
}

const EMPTY_FORM: ApiKeyCreateForm = {
  name: '',
  tenant_id: '',
  user_id: '',
};

export default function AdminApiKeysPage() {
  const { adminKey } = useApiKey();

  const [keys, setKeys] = useState<ApiKeyRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  // Per-tenant usage summary
  const [usageRange, setUsageRange] = useState<UsageRange>('7d');
  const [usageSummary, setUsageSummary] =
    useState<TenantUsageSummaryResponse | null>(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState<string | null>(null);

  // Create form
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<ApiKeyCreateForm>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Reveal plaintext
  const [revealedKey, setRevealedKey] = useState<{
    keyId: number;
    plaintext: string;
  } | null>(null);

  const headers = useCallback((): Record<string, string> => {
    const h: Record<string, string> = { 'Content-Type': 'application/json' };
    if (adminKey) h['X-Admin-Key'] = adminKey;
    return h;
  }, [adminKey]);

  useEffect(() => {
    if (!adminKey) {
      return;
    }
    let ignore = false;
    const load = async () => {
      try {
        const res = await fetch(`${API_BASE}/?limit=200`, {
          headers: headers(),
        });
        if (!res.ok) {
          const text = await res.text();
          throw new Error(text || `Failed to load API keys (${res.status})`);
        }
        const result = await res.json();
        const payload: ApiKeyListResponse = result.response ?? result;
        if (!ignore) {
          setKeys(payload.response ?? []);
          setError(null);
        }
      } catch (e) {
        if (!ignore) {
          setError(
            e instanceof Error ? e.message : 'An unknown error occurred'
          );
        }
      } finally {
        if (!ignore) setLoading(false);
      }
    };
    load();
    return () => {
      ignore = true;
    };
  }, [adminKey, headers, refreshKey]);

  useEffect(() => {
    if (!adminKey) {
      return;
    }
    let ignore = false;
    const loadUsage = async () => {
      setUsageLoading(true);
      try {
        const res = await fetch(
          `${API_ROOT}/api/v1/admin/tenants/usage?time_range=${usageRange}`,
          { headers: headers() }
        );
        if (!res.ok) {
          const text = await res.text();
          throw new Error(
            text || `Failed to load tenant usage (${res.status})`
          );
        }
        const result = await res.json();
        const payload: TenantUsageSummaryResponse = result.response ?? result;
        if (!ignore) {
          setUsageSummary(payload);
          setUsageError(null);
        }
      } catch (e) {
        if (!ignore) {
          setUsageError(
            e instanceof Error ? e.message : 'An unknown error occurred'
          );
        }
      } finally {
        if (!ignore) setUsageLoading(false);
      }
    };
    loadUsage();
    return () => {
      ignore = true;
    };
  }, [adminKey, headers, usageRange, refreshKey]);

  const refresh = () => {
    setNotice(null);
    setError(null);
    setLoading(true);
    setRefreshKey((k) => k + 1);
  };

  if (!adminKey) {
    return (
      <div className="flex-1 overflow-y-auto p-4 sm:p-6 md:p-10 bg-background">
        <div className="max-w-2xl mx-auto mt-10">
          <Card size="3" className="p-8 border-border/80 space-y-4 text-center">
            <div className="flex justify-center">
              <div className="p-3 rounded-xl bg-warning-surface text-warning border border-warning-border">
                <ShieldAlert className="w-7 h-7" />
              </div>
            </div>
            <Heading size="5">Admin API Key required</Heading>
            <Text color="gray" size="2">
              API key management is an operator action. It authenticates with a
              scoped{' '}
              <code className="font-mono text-[11px] bg-muted/60 px-1 py-0.5 rounded">
                X-Admin-Key
              </code>{' '}
              — your tenant API key will not work here.
            </Text>
            <Card
              size="1"
              className="p-4 bg-muted/30 border-border/60 text-left"
            >
              <Text size="1" color="gray" as="p">
                Mint a key on the machine running the gateway:
              </Text>
              <pre className="mt-2 p-3 rounded-lg bg-muted/60 text-[11px] font-mono overflow-x-auto">
                {`python -m app.scripts.create_admin_key create \\
  --name ops --scopes keys:read,keys:write`}
              </pre>
              <Text size="1" color="gray" as="p">
                The plaintext is shown once. Paste it into Settings → Admin API
                Key.
              </Text>
            </Card>
            <Link href="/settings">
              <Button color="blue" variant="solid">
                <User className="w-4 h-4" /> Open Settings
              </Button>
            </Link>
          </Card>
        </div>
      </div>
    );
  }

  const openCreate = () => {
    setForm({ ...EMPTY_FORM });
    setFormError(null);
    setFormOpen(true);
  };

  const closeForm = () => {
    setFormOpen(false);
    setForm({ ...EMPTY_FORM });
    setFormError(null);
  };

  const copyPlaintext = (plaintext: string) => {
    navigator.clipboard.writeText(plaintext);
    setNotice('Copied to clipboard. It will not be shown again.');
  };

  const createKey = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setFormError(null);

    try {
      const res = await fetch(`${API_BASE}/`, {
        method: 'POST',
        headers: headers(),
        body: JSON.stringify({
          name: form.name.trim(),
          tenant_id: form.tenant_id.trim(),
          user_id: form.user_id.trim() || null,
        }),
      });

      if (!res.ok) {
        const text = await res.text();
        throw new Error(text || `Failed to create key (${res.status})`);
      }

      const result = await res.json();
      const payload = result.response ?? result;
      const created: ApiKeyCreatedPayload = payload;

      closeForm();
      setNotice(
        'API key created. Copy the plaintext below — it is shown once.'
      );
      setRevealedKey({ keyId: created.id, plaintext: created.api_key });
      setRefreshKey((k) => k + 1);
    } catch (err) {
      setFormError(
        err instanceof Error ? err.message : 'An unknown error occurred'
      );
    } finally {
      setSaving(false);
    }
  };

  const rotateKey = async (keyId: number) => {
    setNotice(null);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/${keyId}/rotate`, {
        method: 'POST',
        headers: headers(),
        body: JSON.stringify({ grace_hours: 24 }),
      });
      if (!res.ok) {
        const text = await res.text();
        throw new Error(text || `Rotate failed (${res.status})`);
      }
      const result = await res.json();
      const payload = result.response ?? result;
      const rotated: { new_key: ApiKeyCreatedPayload } = payload;
      setRevealedKey({
        keyId: rotated.new_key.id,
        plaintext: rotated.new_key.api_key,
      });
      setNotice(
        'Key rotated. New plaintext shown once — the old key remains valid for 24h.'
      );
      setRefreshKey((k) => k + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'An unknown error occurred');
    }
  };

  const revokeKey = async (keyId: number) => {
    setNotice(null);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/${keyId}`, {
        method: 'DELETE',
        headers: headers(),
      });
      if (!res.ok) {
        const text = await res.text();
        throw new Error(text || `Revoke failed (${res.status})`);
      }
      setNotice('API key revoked.');
      if (revealedKey?.keyId === keyId) setRevealedKey(null);
      setRefreshKey((k) => k + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'An unknown error occurred');
    }
  };

  const updateField = (field: keyof ApiKeyCreateForm, value: string) => {
    setForm((prev) => ({ ...prev, [field]: value }));
  };

  return (
    <div className="flex-1 overflow-y-auto p-4 sm:p-6 md:p-10 bg-background">
      <div className="max-w-6xl mx-auto space-y-6">
        {/* Page header */}
        <div className="border-b border-border/60 pb-6">
          <div className="flex items-center justify-between gap-4 flex-wrap">
            <div className="flex items-center gap-3">
              <div className="p-2.5 rounded-xl bg-primary/10 text-primary border border-primary/20">
                <User className="w-6 h-6" />
              </div>
              <div>
                <Heading size="7" className="tracking-tight">
                  API Key Management
                </Heading>
                <Text color="gray" size="2" mt="1">
                  Mint, rotate, and revoke tenant API keys. Plaintext is shown
                  exactly once at creation and is never recoverable afterward.
                </Text>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <Button
                variant="soft"
                color="gray"
                size="2"
                onClick={refresh}
                disabled={loading}
              >
                <RefreshCw
                  className={cn('w-4 h-4', loading && 'animate-spin')}
                />
                Refresh
              </Button>
              <Button
                color="blue"
                variant="solid"
                size="2"
                onClick={openCreate}
              >
                <Plus className="w-4 h-4" /> New Key
              </Button>
            </div>
          </div>
        </div>

        {/* Notices */}
        {notice && (
          <div className="flex flex-wrap items-center gap-2 p-3 rounded-lg bg-success-surface border border-success-border text-success text-xs">
            <Check className="w-4 h-4 shrink-0" />
            <span className="min-w-0 break-words">{notice}</span>
            {revealedKey && (
              <Button
                type="button"
                size="1"
                variant="soft"
                color="blue"
                onClick={() => copyPlaintext(revealedKey.plaintext)}
                className="ml-auto"
              >
                <Copy className="w-3 h-3" /> Copy plaintext
              </Button>
            )}
          </div>
        )}
        {error && (
          <div className="flex items-center gap-2 p-3 rounded-lg bg-danger-surface border border-danger-border text-danger text-xs">
            <AlertCircle className="w-4 h-4" />
            {error}
          </div>
        )}

        {/* Create form */}
        {formOpen && (
          <Card size="2" className="space-y-4 border-primary/30">
            <div className="flex items-center justify-between">
              <Heading size="3">New API Key</Heading>
              <button
                onClick={closeForm}
                className="text-muted-foreground hover:text-foreground transition-colors"
                aria-label="Close form"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={createKey} className="space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <div className="space-y-1.5">
                  <label className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                    <User className="w-3.5 h-3.5" /> Name
                  </label>
                  <TextField.Root
                    value={form.name}
                    onChange={(e) => updateField('name', e.target.value)}
                    placeholder="e.g. Production Backend"
                    className="font-mono text-sm"
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                    Tenant ID
                  </label>
                  <TextField.Root
                    value={form.tenant_id}
                    onChange={(e) => updateField('tenant_id', e.target.value)}
                    placeholder="e.g. acme-corp"
                    className="font-mono text-sm"
                  />
                  <Text size="1" color="gray">
                    The gateway resolves tenant identity from this key.
                  </Text>
                </div>

                <div className="space-y-1.5">
                  <label className="text-xs font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1.5">
                    User ID (optional)
                  </label>
                  <TextField.Root
                    value={form.user_id}
                    onChange={(e) => updateField('user_id', e.target.value)}
                    placeholder="e.g. user-42"
                    className="font-mono text-sm"
                  />
                  <Text size="1" color="gray">
                    Leave blank for tenant-scoped access only.
                  </Text>
                </div>
              </div>

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-border/50">
                <Button
                  type="button"
                  variant="soft"
                  color="gray"
                  onClick={closeForm}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  color="blue"
                  variant="solid"
                  disabled={saving}
                >
                  {saving ? 'Creating...' : 'Create Key'}
                </Button>
              </div>

              {formError && (
                <div className="flex items-start gap-2 p-3 rounded-lg bg-danger-surface border border-danger-border text-danger text-xs">
                  <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
                  <span>{formError}</span>
                </div>
              )}
            </form>
          </Card>
        )}

        {/* Revealed plaintext card */}
        {revealedKey && (
          <Card
            size="2"
            className="space-y-3 border-warning-surface bg-warning-surface/20"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <Heading size="3">Key Plaintext (shown once)</Heading>
                <Text size="1" color="gray">
                  Copy this now — it cannot be retrieved again. The key prefix
                  below is shown in the list for identification only.
                </Text>
              </div>
              <button
                onClick={() => setRevealedKey(null)}
                className="text-muted-foreground hover:text-foreground transition-colors"
                aria-label="Dismiss"
              >
                <X className="w-5 h-5" />
              </button>
            </div>
            <div className="flex flex-col sm:flex-row sm:items-center gap-2">
              <code className="flex-1 min-w-0 font-mono text-xs bg-muted p-3 rounded-lg break-all text-foreground">
                {revealedKey.plaintext}
              </code>
              <Button
                size="1"
                variant="soft"
                color="blue"
                onClick={() => copyPlaintext(revealedKey.plaintext)}
                className="self-end sm:self-auto"
              >
                <Copy className="w-3 h-3" />
              </Button>
            </div>
            <Text size="1" color="gray" className="mt-1">
              Scope this key to a tenant in Settings or pass it as
              <code className="font-mono text-[11px]">X-API-Key</code> on chat
              requests.
            </Text>
          </Card>
        )}

        {/* Per-tenant usage summary */}
        <Card size="2" className="p-0 overflow-hidden border-border/80">
          <div className="p-4 border-b border-border/60 flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
            <div>
              <Heading size="3" className="flex items-center gap-2">
                <BarChart3 className="w-5 h-5 text-primary" />
                Per-Tenant Usage Summary
              </Heading>
              <Text size="1" color="gray" as="p" mt="1">
                Requests, spend, tokens, latency, cache efficiency, and key
                health per tenant. Key material is never included.
              </Text>
            </div>
            <div className="flex items-center gap-2">
              <div className="flex items-center gap-1 p-1 bg-muted/60 border border-border/60 rounded-xl">
                {USAGE_RANGES.map((range) => {
                  const isActive = usageRange === range.value;
                  return (
                    <button
                      key={range.value}
                      type="button"
                      onClick={() => setUsageRange(range.value)}
                      disabled={usageLoading}
                      className={cn(
                        'px-2.5 py-1 text-xs font-medium rounded-lg transition-all whitespace-nowrap',
                        isActive
                          ? 'bg-background text-foreground shadow-sm font-semibold border border-border/80'
                          : 'text-muted-foreground hover:text-foreground hover:bg-background/40',
                        usageLoading && 'opacity-60 cursor-not-allowed'
                      )}
                    >
                      {range.label}
                    </button>
                  );
                })}
              </div>
              {usageLoading && (
                <Clock className="w-4 h-4 animate-spin text-muted-foreground" />
              )}
            </div>
          </div>

          {usageError && !usageSummary ? (
            <div className="p-6 text-center space-y-2">
              <div className="text-sm font-medium text-danger">
                Failed to load tenant usage
              </div>
              <div className="text-xs text-danger">{usageError}</div>
              <button
                onClick={refresh}
                className="mt-2 px-3 py-1 bg-primary text-primary-foreground text-xs rounded-md"
              >
                Retry
              </button>
            </div>
          ) : !usageSummary || usageSummary.tenants.length === 0 ? (
            <div className="py-12 flex flex-col items-center justify-center text-muted-foreground space-y-2 px-4">
              <Activity className="w-7 h-7 opacity-40" />
              <div className="font-semibold text-foreground text-sm">
                No tenant usage yet
              </div>
              <div className="text-xs text-muted-foreground max-w-sm text-center">
                Create a key for a tenant and send traffic in this window; its
                spend, latency, and key health will appear here.
              </div>
              {usageError && (
                <div className="text-xs text-danger">{usageError}</div>
              )}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-border/60 bg-muted/30 text-muted-foreground uppercase tracking-wider font-semibold text-[10px]">
                    <th className="py-3 px-4">Tenant</th>
                    <th className="py-3 px-4 text-right">Requests</th>
                    <th className="py-3 px-4 text-right">Tokens</th>
                    <th className="py-3 px-4 text-right">Spend</th>
                    <th className="py-3 px-4 text-right">Avg Latency</th>
                    <th className="py-3 px-4 text-right">Cache Hit</th>
                    <th className="py-3 px-4 text-right">Keys</th>
                    <th className="py-3 px-4">Last Activity</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/40">
                  {usageSummary.tenants.map((tenant) => (
                    <tr
                      key={tenant.tenant_id}
                      className="hover:bg-muted/40 transition-colors"
                    >
                      <td className="py-3.5 px-4 font-mono text-[11px] font-semibold text-foreground">
                        {tenant.tenant_id}
                      </td>
                      <td className="py-3.5 px-4 text-right font-mono text-[11px]">
                        {tenant.requests.toLocaleString()}
                      </td>
                      <td className="py-3.5 px-4 text-right font-mono text-[11px] text-muted-foreground">
                        {tenant.total_tokens.toLocaleString()}
                      </td>
                      <td className="py-3.5 px-4 text-right font-mono text-[11px] font-semibold">
                        ${tenant.total_cost.toFixed(4)}
                      </td>
                      <td className="py-3.5 px-4 text-right font-mono text-[11px]">
                        {tenant.avg_latency_ms > 0
                          ? `${tenant.avg_latency_ms.toFixed(1)} ms`
                          : '—'}
                      </td>
                      <td className="py-3.5 px-4 text-right font-mono text-[11px]">
                        {tenant.requests > 0
                          ? `${tenant.cache_hit_rate.toFixed(1)}%`
                          : '—'}
                      </td>
                      <td className="py-3.5 px-4 text-right">
                        <Badge
                          color={tenant.active_keys > 0 ? 'green' : 'gray'}
                          variant="soft"
                          size="1"
                        >
                          {tenant.active_keys}/{tenant.total_keys} active
                        </Badge>
                      </td>
                      <td className="py-3.5 px-4 text-muted-foreground font-mono text-[10px] whitespace-nowrap">
                        {tenant.last_request_at
                          ? new Date(tenant.last_request_at).toLocaleString(
                              [],
                              {
                                month: 'short',
                                day: 'numeric',
                                hour: '2-digit',
                                minute: '2-digit',
                              }
                            )
                          : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        {/* Keys table */}
        <Card size="2" className="p-0 overflow-hidden border-border/80">
          {loading && !keys.length ? (
            <div className="py-20 flex flex-col items-center justify-center text-muted-foreground gap-2">
              <Clock className="w-6 h-6 animate-spin" />
              <div className="text-sm">Loading API keys...</div>
            </div>
          ) : error && !keys.length ? (
            <div className="py-16 text-center space-y-2">
              <div className="text-sm font-medium text-danger">
                Failed to load API keys
              </div>
              <div className="text-xs text-danger">{error}</div>
              <button
                onClick={refresh}
                className="mt-2 px-3 py-1 bg-primary text-primary-foreground text-xs rounded-md"
              >
                Retry
              </button>
            </div>
          ) : keys.length === 0 ? (
            <div className="py-20 flex flex-col items-center justify-center text-muted-foreground space-y-2">
              <User className="w-8 h-8 opacity-40 mb-1" />
              <div className="font-semibold text-foreground">
                No API keys found
              </div>
              <div className="text-xs text-muted-foreground max-w-sm text-center">
                Create your first key to provision tenant access to the gateway.
              </div>
              <button
                onClick={openCreate}
                className="mt-3 px-3 py-1.5 bg-primary text-primary-foreground text-xs font-medium rounded-lg hover:opacity-90"
              >
                Create your first key
              </button>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-border/60 bg-muted/30 text-muted-foreground uppercase tracking-wider font-semibold text-[10px]">
                    <th className="py-3 px-4">ID</th>
                    <th className="py-3 px-4">Name</th>
                    <th className="py-3 px-4">Prefix</th>
                    <th className="py-3 px-4">Tenant</th>
                    <th className="py-3 px-4">User</th>
                    <th className="py-3 px-4">Status</th>
                    <th className="py-3 px-4">Created</th>
                    <th className="py-3 px-4 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/40 font-normal">
                  {keys.map((key) => (
                    <tr
                      key={key.id}
                      className={cn(
                        'hover:bg-muted/40 transition-colors',
                        !key.is_active && 'opacity-60'
                      )}
                    >
                      <td className="py-3.5 px-4 font-mono text-[11px] text-muted-foreground">
                        {key.id}
                      </td>

                      <td className="py-3.5 px-4 font-mono text-[11px] text-foreground">
                        {key.name}
                      </td>

                      <td className="py-3.5 px-4 font-mono text-[11px] text-muted-foreground">
                        {key.key_prefix}…
                      </td>

                      <td className="py-3.5 px-4 font-mono text-[11px] text-foreground">
                        {key.tenant_id}
                      </td>

                      <td className="py-3.5 px-4 font-mono text-[11px] text-muted-foreground">
                        {key.user_id ?? (
                          <span className="text-muted-foreground italic">
                            —
                          </span>
                        )}
                      </td>

                      <td className="py-3.5 px-4">
                        {key.is_active ? (
                          <Badge color="green" variant="soft" size="1">
                            Active
                          </Badge>
                        ) : (
                          <Badge color="gray" variant="soft" size="1">
                            Revoked
                          </Badge>
                        )}
                      </td>

                      <td className="py-3.5 px-4 text-muted-foreground font-mono text-[10px] whitespace-nowrap">
                        {new Date(key.created_at).toLocaleDateString([], {
                          month: 'short',
                          day: 'numeric',
                          hour: '2-digit',
                          minute: '2-digit',
                        })}
                      </td>

                      <td className="py-3.5 px-4">
                        <div className="flex items-center justify-end gap-1">
                          {key.is_active && (
                            <button
                              onClick={() => rotateKey(key.id)}
                              className="p-1.5 rounded-md text-muted-foreground hover:text-warning hover:bg-warning-surface/20 transition-colors"
                              title="Rotate key"
                            >
                              <Zap className="w-3.5 h-3.5" />
                            </button>
                          )}
                          <button
                            onClick={() => revokeKey(key.id)}
                            className="p-1.5 rounded-md text-muted-foreground hover:text-danger hover:bg-danger-surface/20 transition-colors"
                            title="Revoke key"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

'use client';

import {
  AlertTriangle,
  Gauge,
  Route,
  ShieldAlert,
  Timer,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  type CallerQuota,
  type RoutingAttempt,
  type RoutingDiagnostics,
  describeAttempt,
  formatQuotaCount,
} from '@/lib/caller-diagnostics';

export function CallerQuotaBadge({ quota }: { quota: CallerQuota | null }) {
  if (!quota) return null;
  const rpm = quota.rpm;
  const tpm = quota.tpm;
  const rpmPct = rpm.limit > 0 ? rpm.remaining / rpm.limit : 0;
  const tpmPct = tpm.limit > 0 ? tpm.remaining / tpm.limit : 0;
  const low = rpmPct <= 0.2 || tpmPct <= 0.2;
  const scope = quota.scope === 'api_key' ? 'API key' : quota.scope === 'anonymous' ? 'Anonymous caller' : 'Caller';
  const title = [
    `${scope} quota${quota.uses_defaults ? ' (gateway defaults)' : ''}`,
    `RPM ${rpm.used}/${rpm.limit} used · ${rpm.remaining} remaining · resets in ${rpm.reset_seconds}s`,
    `TPM ${tpm.used}/${tpm.limit} used · ${tpm.remaining} remaining · resets in ${tpm.reset_seconds}s`,
    quota.available ? null : 'Live counters unavailable; showing configured limits.',
  ]
    .filter(Boolean)
    .join('\n');

  return (
    <span
      title={title}
      className={cn(
        'inline-flex items-center gap-2 rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium',
        low
          ? 'border-warning-border bg-warning-surface text-warning'
          : 'border-border/60 bg-muted/60 text-muted-foreground'
      )}
    >
      <Gauge className="w-3 h-3 shrink-0" />
      <span>
        RPM {rpm.used}/{rpm.limit}
      </span>
      <span className="opacity-50">·</span>
      <span>
        TPM {formatQuotaCount(tpm.used)}/{formatQuotaCount(tpm.limit)}
      </span>
    </span>
  );
}

const OUTCOME_STYLE: Record<string, string> = {
  success: 'border-success-border bg-success-surface text-success',
  skipped: 'border-warning-border bg-warning-surface text-warning',
  error: 'border-destructive/30 bg-destructive/10 text-destructive',
};

function AttemptRow({
  attempt,
  index,
}: {
  attempt: RoutingAttempt;
  index: number;
}) {
  const outcome = attempt.outcome || 'error';
  const observed = attempt.upstream_limit_observed === true;
  return (
    <li className="flex items-start gap-2 py-1">
      <span className="mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded bg-muted font-mono text-[10px] text-muted-foreground">
        {index + 1}
      </span>
      <span
        className={cn(
          'shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide',
          OUTCOME_STYLE[outcome] ??
            'border-border bg-muted text-muted-foreground'
        )}
      >
        {outcome === 'success' ? 'served' : outcome}
      </span>
      <span className="min-w-0 flex-1 text-[11px] text-muted-foreground">
        <span className="font-mono text-foreground">
          {attempt.service}/{attempt.model}
        </span>{' '}
        — {describeAttempt(attempt)}
        {observed && !attempt.upstream_retry_after_seconds ? (
          <span className="ml-1 text-[10px] text-warning">
            (upstream signal, transient)
          </span>
        ) : null}
      </span>
    </li>
  );
}

export function RoutingDiagnosticsBox({
  routing,
  className,
  defaultOpen,
}: {
  routing: RoutingDiagnostics | null;
  className?: string;
  defaultOpen?: boolean;
}) {
  if (!routing || !routing.attempts || routing.attempts.length === 0) {
    return null;
  }
  const failed = routing.attempts.some((attempt) => attempt.outcome !== 'success');
  const switched = routing.attempts.length > 1;
  const openByDefault = defaultOpen ?? (failed || switched);
  const requested =
    routing.requested_provider || routing.requested_model
      ? [routing.requested_provider, routing.requested_model]
          .filter(Boolean)
          .join(' / ')
      : null;

  return (
    <details
      open={openByDefault}
      className={cn(
        'rounded-lg border border-border/60 bg-muted/30 text-xs',
        className
      )}
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-[11px] font-semibold text-muted-foreground select-none">
        {failed ? (
          <ShieldAlert className="h-3.5 w-3.5 text-warning" />
        ) : (
          <Route className="h-3.5 w-3.5 text-primary" />
        )}
        <span>Routing attempts</span>
        {requested ? (
          <span className="font-mono font-normal text-foreground">
            · requested {requested}
          </span>
        ) : null}
        <span className="ml-auto flex items-center gap-1 font-normal text-[10px]">
          {failed && (
            <AlertTriangle className="h-3 w-3 text-warning" />
          )}
          {switched ? `${routing.attempts.length} tries` : '1 try'}
          {typeof routing.truncated === 'boolean' && routing.truncated
            ? ' (truncated)'
            : ''}
        </span>
      </summary>
      <ul className="border-t border-border/50 px-3 py-1.5">
        {routing.attempts.map((attempt, index) => (
          <AttemptRow
            key={`${attempt.service}-${attempt.model}-${index}`}
            attempt={attempt}
            index={index}
          />
        ))}
      </ul>
      <div className="flex items-center gap-1 border-t border-border/50 px-3 py-1.5 text-[10px] text-muted-foreground">
        <Timer className="h-3 w-3" />
        Upstream limits are observed/transient signals, not guaranteed capacity.
      </div>
    </details>
  );
}

'use client';

import { cn } from '@/lib/utils';
import { Check, Copy } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

interface CopyButtonProps {
  text: string;
  label?: string;
  title?: string;
  className?: string;
  iconClassName?: string;
  showLabel?: boolean;
  stopPropagation?: boolean;
}

export function CopyButton({
  text,
  label = 'Copy',
  title,
  className,
  iconClassName,
  showLabel = true,
  stopPropagation = false,
}: CopyButtonProps) {
  const [copied, setCopied] = useState(false);
  const resetTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current !== null) {
        window.clearTimeout(resetTimerRef.current);
      }
    };
  }, []);

  const handleCopy = async (
    event: React.MouseEvent<HTMLButtonElement>
  ): Promise<void> => {
    if (stopPropagation) {
      event.stopPropagation();
    }
    if (!text) return;

    let didCopy = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        didCopy = true;
      }
    } catch {
      // Fall through to the selection-based fallback below.
    }

    if (!didCopy) {
      try {
        const helper = document.createElement('textarea');
        helper.value = text;
        helper.setAttribute('readonly', '');
        helper.style.position = 'fixed';
        helper.style.opacity = '0';
        document.body.appendChild(helper);
        helper.select();
        document.execCommand('copy');
        document.body.removeChild(helper);
        didCopy = true;
      } catch {
        // Clipboard access is unavailable (e.g. non-secure context).
      }
    }

    if (didCopy) {
      setCopied(true);
      if (resetTimerRef.current !== null) {
        window.clearTimeout(resetTimerRef.current);
      }
      resetTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        resetTimerRef.current = null;
      }, 1800);
    }
  };

  const accessibleLabel = copied ? 'Copied' : (title ?? label);

  return (
    <button
      type="button"
      onClick={(event) => {
        void handleCopy(event);
      }}
      disabled={!text}
      title={accessibleLabel}
      aria-label={accessibleLabel}
      className={cn(
        'inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-card/80 px-2 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40 cursor-pointer',
        className
      )}
    >
      {copied ? (
        <Check className={cn('w-3.5 h-3.5 text-success', iconClassName)} />
      ) : (
        <Copy className={cn('w-3.5 h-3.5', iconClassName)} />
      )}
      {showLabel && <span>{copied ? 'Copied' : label}</span>}
    </button>
  );
}

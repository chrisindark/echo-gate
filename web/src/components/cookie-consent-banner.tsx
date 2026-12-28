'use client';

import { useConsent } from '@/context/consent-context';
import { cn } from '@/lib/utils';
import { Cookie, X } from 'lucide-react';
import Link from 'next/link';
import React, { useEffect, useRef } from 'react';

export function CookieConsentBanner() {
  const {
    consent,
    isHydrated,
    isPreferencesOpen,
    setConsent,
    closePreferences,
  } = useConsent();

  const bannerRef = useRef<HTMLDivElement>(null);
  const shouldShow = isHydrated && (consent === null || isPreferencesOpen);

  useEffect(() => {
    if (!shouldShow || !isPreferencesOpen) return;
    bannerRef.current?.focus();
  }, [shouldShow, isPreferencesOpen]);

  useEffect(() => {
    if (!shouldShow || !isPreferencesOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closePreferences();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [shouldShow, isPreferencesOpen, closePreferences]);

  if (!shouldShow) return null;

  return (
    <div
      ref={bannerRef}
      id="cookie-consent-banner"
      tabIndex={-1}
      role="region"
      aria-label="Cookie and privacy preferences"
      className="fixed inset-x-0 bottom-0 z-50 p-3 sm:p-4 pointer-events-none focus:outline-none"
    >
      <div
        className={cn(
          'pointer-events-auto mx-auto max-w-4xl rounded-2xl border border-border bg-card/95 backdrop-blur-md p-4 shadow-xl',
          isPreferencesOpen && 'ring-2 ring-primary/50'
        )}
      >
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-start gap-3 min-w-0">
            <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-primary/20 bg-primary/10 text-primary">
              <Cookie className="h-4 w-4" aria-hidden="true" />
            </div>
            <div className="space-y-1 text-xs leading-relaxed text-muted-foreground min-w-0">
              <p className="font-semibold text-foreground text-sm">
                Cookies &amp; privacy preferences
              </p>
              <p>
                Echo Gate uses strictly necessary cookies for sign-in and local
                browser storage for your theme and API key settings. With your
                permission, we also enable cookieless Vercel Web Analytics and
                Speed Insights to monitor performance.{' '}
                <Link
                  href="/privacy"
                  className="font-medium text-primary hover:underline"
                >
                  Read our Privacy Policy
                </Link>
                .
              </p>
              {isPreferencesOpen && consent !== null && (
                <p className="text-[11px] text-muted-foreground/90">
                  Current choice:{' '}
                  <span className="font-medium text-foreground">
                    {consent === 'all'
                      ? 'Essential + optional analytics'
                      : 'Essential only'}
                  </span>
                </p>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0 sm:pl-4">
            <button
              type="button"
              onClick={() => setConsent('essential')}
              className={cn(
                'flex-1 sm:flex-none rounded-lg border border-border bg-background px-3.5 py-2 text-xs font-medium text-foreground transition-colors hover:bg-muted cursor-pointer whitespace-nowrap',
                consent === 'essential' && 'ring-1 ring-primary/40'
              )}
            >
              Essential only
            </button>
            <button
              type="button"
              onClick={() => setConsent('all')}
              className={cn(
                'flex-1 sm:flex-none rounded-lg border border-primary bg-primary px-3.5 py-2 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90 cursor-pointer whitespace-nowrap',
                consent === 'all' && 'ring-1 ring-primary/40'
              )}
            >
              Accept analytics
            </button>
            {isPreferencesOpen && consent !== null && (
              <button
                type="button"
                onClick={closePreferences}
                aria-label="Close cookie preferences"
                className="rounded-lg p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function CookiePreferencesButton({
  className,
  children = 'Cookie Preferences',
}: {
  className?: string;
  children?: React.ReactNode;
}) {
  const { openPreferences, isPreferencesOpen } = useConsent();
  return (
    <button
      type="button"
      onClick={openPreferences}
      aria-controls="cookie-consent-banner"
      aria-expanded={isPreferencesOpen}
      className={cn('cursor-pointer', className)}
    >
      {children}
    </button>
  );
}

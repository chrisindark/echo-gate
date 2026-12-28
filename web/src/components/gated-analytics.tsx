'use client';

import { useConsent } from '@/context/consent-context';
import { Analytics } from '@vercel/analytics/next';
import { SpeedInsights } from '@vercel/speed-insights/next';
import React, { useEffect } from 'react';

const SCRIPT_SRC_MARKERS = [
  '/_vercel/insights/script.js',
  '/_vercel/speed-insights/script.js',
  'va.vercel-scripts.com',
];

type AnalyticsWindow = Window & {
  va?: (...args: unknown[]) => void;
  vaq?: unknown[];
  vam?: string;
  si?: (...args: unknown[]) => void;
  siq?: unknown[];
};

function removeAnalytics() {
  const analyticsWindow = window as AnalyticsWindow;
  analyticsWindow.va?.('beforeSend', () => null);
  analyticsWindow.si?.('beforeSend', () => null);
  document.querySelectorAll<HTMLScriptElement>('script[src]').forEach((script) => {
    const src = script.getAttribute('src') || '';
    if (SCRIPT_SRC_MARKERS.some((marker) => src.includes(marker))) {
      script.remove();
    }
  });
  delete analyticsWindow.va;
  delete analyticsWindow.vaq;
  delete analyticsWindow.vam;
  delete analyticsWindow.si;
  delete analyticsWindow.siq;
}

export function GatedAnalytics() {
  const { consent } = useConsent();

  useEffect(() => {
    if (consent !== 'all') {
      removeAnalytics();
    }
  }, [consent]);

  if (consent !== 'all') return null;

  return (
    <>
      <Analytics />
      <SpeedInsights />
    </>
  );
}

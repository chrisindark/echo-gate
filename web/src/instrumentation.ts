import * as Sentry from '@sentry/nextjs';
import { publicEnv } from './lib/env';
import { scrubSentryEvent } from './lib/sentry';

export async function register() {
  const dsn = (
    process.env.SENTRY_DSN || publicEnv.NEXT_PUBLIC_SENTRY_DSN
  )?.trim();
  if (!dsn) return;

  Sentry.init({
    dsn,
    tracesSampleRate: 0.1,
    beforeSend: (event) => scrubSentryEvent(event),
  });
}

export const onRequestError = Sentry.captureRequestError;

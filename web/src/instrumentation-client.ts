import * as Sentry from '@sentry/nextjs';
import { scrubSentryEvent } from './lib/sentry';

import { publicEnv } from './lib/env';

const dsn = publicEnv.NEXT_PUBLIC_SENTRY_DSN?.trim();

if (dsn) {
  Sentry.init({
    dsn,
    tracesSampleRate: 0.1,
    beforeSend: (event) => scrubSentryEvent(event),
  });
}

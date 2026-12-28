import { CookiePreferencesButton } from '@/components/cookie-consent-banner';
import Link from 'next/link';
import React from 'react';

export function AuthPageFooter() {
  return (
    <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
      <Link href="/privacy" className="hover:text-foreground transition-colors">
        Privacy &amp; Cookies
      </Link>
      <CookiePreferencesButton className="hover:text-foreground transition-colors">
        Cookie Preferences
      </CookiePreferencesButton>
    </div>
  );
}

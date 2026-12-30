'use client';

import { AppSidebar } from '@/components/app-sidebar';
import { SiteNavbar } from '@/components/site-navbar';
import { Menu, Sparkles } from 'lucide-react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import React, { useState } from 'react';

const PUBLIC_SHELL_PREFIXES = [
  '/',
  '/login',
  '/signup',
  '/forgot-password',
  '/reset-password',
  '/privacy',
];

const CONSOLE_TITLES: [string, string][] = [
  ['/playground', 'Playground'],
  ['/conversations', 'Conversations'],
  ['/analytics', 'Analytics'],
  ['/traces', 'Traces'],
  ['/quota', 'Quota'],
  ['/admin/cache', 'Cache Admin'],
  ['/admin/explorer', 'Cache Explorer'],
  ['/admin/policies', 'Tenant Policies'],
  ['/admin/keys', 'API Keys'],
  ['/orgs', 'Organizations'],
  ['/settings', 'Settings'],
];

function isPublicShellRoute(pathname: string): boolean {
  if (pathname === '/') return true;
  return PUBLIC_SHELL_PREFIXES.some(
    (prefix) => prefix !== '/' && pathname.startsWith(prefix)
  );
}

function getConsoleTitle(pathname: string): string {
  const match = CONSOLE_TITLES.find(
    ([prefix]) => pathname === prefix || pathname.startsWith(`${prefix}/`)
  );
  return match?.[1] ?? 'Echo Gate';
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isPublicShell = isPublicShellRoute(pathname);
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);
  const [prevPathname, setPrevPathname] = useState(pathname);

  if (prevPathname !== pathname) {
    setPrevPathname(pathname);
    setIsMobileNavOpen(false);
  }

  if (isPublicShell) {
    return (
      <div className="flex-1 flex flex-col min-h-dvh w-full overflow-y-auto bg-background">
        <SiteNavbar />
        <main className="flex-1 flex flex-col w-full min-w-0">{children}</main>
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col h-dvh w-full overflow-hidden">
      <header className="md:hidden h-14 shrink-0 border-b border-border bg-card/60 backdrop-blur-xs px-3 flex items-center gap-2 z-30">
        <button
          type="button"
          onClick={() => setIsMobileNavOpen(true)}
          className="p-2 -ml-1 rounded-lg border border-border/80 bg-card hover:bg-muted text-foreground transition-colors cursor-pointer"
          aria-label="Open navigation"
          aria-controls="app-mobile-navigation"
          aria-expanded={isMobileNavOpen}
        >
          <Menu className="w-4 h-4" />
        </button>
        <Link
          href="/"
          className="flex items-center gap-2 min-w-0 rounded-lg py-1 pr-2"
        >
          <span className="w-7 h-7 rounded-lg bg-primary/10 border border-primary/20 flex items-center justify-center text-primary shrink-0">
            <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
          </span>
          <span className="text-sm font-semibold text-foreground truncate">
            {getConsoleTitle(pathname)}
          </span>
        </Link>
      </header>
      <div className="flex-1 flex flex-row min-h-0 w-full overflow-hidden">
        <React.Suspense fallback={null}>
          <AppSidebar
            mobileOpen={isMobileNavOpen}
            onMobileOpenChange={setIsMobileNavOpen}
          />
        </React.Suspense>
        <main className="flex-1 flex flex-col h-full overflow-hidden min-w-0">
          {children}
        </main>
      </div>
    </div>
  );
}

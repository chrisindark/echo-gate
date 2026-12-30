'use client';

import { useApiKey } from '@/context/api-key-context';
import { useAuth } from '@/context/auth-context';
import { useTheme } from '@/components/theme-provider';
import { cn } from '@/lib/utils';
import { AnimatePresence, motion } from 'framer-motion';
import {
  Activity,
  BarChart3,
  Building2,
  ChevronDown,
  Database,
  GaugeCircle,
  Home,
  Key,
  LogIn,
  LogOut,
  MessagesSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Sun,
  Moon,
  Terminal,
  UserPlus,
  X,
} from 'lucide-react';
import Link from 'next/link';
import { usePathname, useRouter } from 'next/navigation';
import { useEffect, useId, useState, useSyncExternalStore } from 'react';

const SIDEBAR_COLLAPSED_KEY = 'echo_gate_sidebar_collapsed';

interface AppSidebarProps {
  mobileOpen?: boolean;
  onMobileOpenChange?: (open: boolean) => void;
}

export function AppSidebar({
  mobileOpen,
  onMobileOpenChange,
}: AppSidebarProps = {}) {
  const pathname = usePathname();
  const router = useRouter();
  const { apiKey, adminKey } = useApiKey();
  const {
    user,
    tenantId,
    organizations,
    pendingInvitations,
    activeOrganizationId,
    activeOrganization,
    setActiveOrganizationId,
    signOut,
  } = useAuth();
  const workspaceSelectId = useId();
  const { toggleTheme } = useTheme();
  const isClient = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false
  );

  // Desktop collapse state (w-64 vs w-16 icon rail)
  const [isCollapsed, setIsCollapsed] = useState(() => {
    if (typeof window === 'undefined') return false;
    try {
      return localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === 'true';
    } catch {
      return false;
    }
  });
  // Mobile overlay open state (owned by AppShell when provided so the mobile
  // top bar trigger and drawer stay in sync).
  const [internalMobileOpen, setInternalMobileOpen] = useState(false);
  const isMobileOpen = mobileOpen ?? internalMobileOpen;
  const [signingOut, setSigningOut] = useState(false);

  const setMobileOpen = (open: boolean) => {
    if (onMobileOpenChange) {
      onMobileOpenChange(open);
    } else {
      setInternalMobileOpen(open);
    }
  };

  useEffect(() => {
    if (!isMobileOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (onMobileOpenChange) onMobileOpenChange(false);
        else setInternalMobileOpen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isMobileOpen, onMobileOpenChange]);

  // Keyboard shortcut Ctrl+B or Cmd+B to toggle collapse
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
        e.preventDefault();
        setIsCollapsed((prev) => {
          const next = !prev;
          try {
            localStorage.setItem(SIDEBAR_COLLAPSED_KEY, String(next));
          } catch {
            // ignore
          }
          return next;
        });
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  const toggleCollapsed = () => {
    setIsCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_COLLAPSED_KEY, String(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const handleSignOut = async () => {
    setSigningOut(true);
    try {
      await signOut();
      router.push('/');
      router.refresh();
    } finally {
      setSigningOut(false);
    }
  };

  const routes = [
    { name: 'Playground', path: '/playground', icon: Terminal },
    { name: 'Conversations', path: '/conversations', icon: MessagesSquare },
    { name: 'Analytics', path: '/analytics', icon: BarChart3 },
    { name: 'Traces', path: '/traces', icon: Activity },
    { name: 'Quota', path: '/quota', icon: GaugeCircle },
    { name: 'Cache Admin', path: '/admin/cache', icon: Database },
    { name: 'Cache Explorer', path: '/admin/explorer', icon: Search },
    ...(isClient && adminKey
      ? [
          {
            name: 'Tenant Policies',
            path: '/admin/policies',
            icon: ShieldCheck,
          },
          {
            name: 'Keys',
            path: '/admin/keys',
            icon: Key,
          },
        ]
      : []),
    { name: 'Organizations', path: '/orgs', icon: Building2 },
    { name: 'Settings', path: '/settings', icon: Settings },
  ];

  const sidebarContent = (collapsed: boolean) => (
    <div className="flex flex-col h-full select-none">
      {/* Header */}
      <div
        className={cn(
          'h-12 border-b border-border flex items-center justify-between shrink-0',
          collapsed ? 'px-3' : 'pl-3 pr-10 md:pr-2.5'
        )}
      >
        {!collapsed ? (
          <>
            <Link
              href="/"
              title="Back to Echo Gate Home"
              className="flex items-center gap-2.5 min-w-0 group hover:opacity-90 transition-opacity"
            >
              <div className="w-8 h-8 rounded-lg bg-primary/10 border border-primary/20 flex items-center justify-center shrink-0 text-primary group-hover:bg-primary/15 transition-colors">
                <Sparkles className="w-4 h-4" />
              </div>
              <div className="min-w-0">
                <div className="text-sm font-bold text-foreground truncate leading-tight tracking-tight">
                  Echo Gate
                </div>
                <div className="flex items-center gap-1.5 mt-0.5">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
                  <span className="text-[10px] text-muted-foreground font-mono">
                    Gateway Console
                  </span>
                </div>
              </div>
            </Link>
            <button
              type="button"
              onClick={toggleCollapsed}
              className="p-1.5 rounded-md hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer hidden md:flex items-center justify-center"
              title="Collapse sidebar (Ctrl+B)"
            >
              <PanelLeftClose className="w-4 h-4" />
            </button>
          </>
        ) : (
          <div className="w-full flex justify-center">
            <button
              type="button"
              onClick={toggleCollapsed}
              className="w-9 h-9 rounded-lg bg-primary/10 border border-primary/20 flex items-center justify-center text-primary hover:bg-primary/20 transition-colors group cursor-pointer"
              title="Expand sidebar (Ctrl+B)"
            >
              <PanelLeftOpen className="w-4 h-4 transition-transform group-hover:scale-110" />
            </button>
          </div>
        )}
      </div>

      {/* Workspace Switcher */}
      {user && !collapsed && (
        <div className="px-2.5 py-2 border-b border-border/70 bg-muted/20 space-y-1.5 shrink-0">
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor={workspaceSelectId}
              className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground flex items-center gap-1"
            >
              <Building2 className="w-3 h-3" aria-hidden="true" />
              <span>Workspace</span>
            </label>
            <Link
              href="/orgs"
              className="inline-flex items-center gap-1 text-[10px] font-medium text-primary hover:underline"
            >
              <span>Manage</span>
              {pendingInvitations.length > 0 && (
                <span className="inline-flex items-center justify-center rounded-full bg-amber-500/20 border border-amber-500/40 text-warning px-1.5 py-0.25 text-[9px] font-semibold">
                  {pendingInvitations.length} invite
                </span>
              )}
            </Link>
          </div>
          <div className="relative">
            <select
              id={workspaceSelectId}
              value={activeOrganizationId !== null ? String(activeOrganizationId) : ''}
              onChange={(e) => {
                const raw = e.target.value;
                setActiveOrganizationId(raw ? Number.parseInt(raw, 10) : null);
              }}
              className="w-full appearance-none rounded-lg border border-border bg-card pl-2.5 pr-7 py-1.5 text-xs font-medium text-foreground focus-visible:outline-2 focus-visible:outline-primary cursor-pointer truncate"
            >
              <option value="">Personal Tenant</option>
              {organizations.length > 0 && (
                <optgroup label="Organizations">
                  {organizations.map((org) => (
                    <option key={org.id} value={String(org.id)}>
                      {org.name}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
            <ChevronDown
              className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-muted-foreground"
              aria-hidden="true"
            />
          </div>
        </div>
      )}

      {/* Navigation */}
      <nav
        aria-label="Console"
        className="flex-1 py-2 px-1.5 space-y-0.5 overflow-y-auto"
      >
        {!collapsed && (
          <Link
            href="/"
            className="flex items-center gap-2.5 px-2.5 py-1 mb-0.5 rounded-lg text-[11px] font-medium text-muted-foreground hover:text-foreground hover:bg-muted/50 transition-colors"
          >
            <Home className="w-3.5 h-3.5 shrink-0" />
            <span className="truncate">Home &amp; Overview</span>
          </Link>
        )}
        {routes.map((route) => {
          const isActive =
            pathname === route.path || pathname.startsWith(`${route.path}/`);

          if (collapsed) {
            return (
              <Link
                key={route.path}
                href={route.path}
                aria-current={isActive ? 'page' : undefined}
                title={route.name}
                className={cn(
                  'relative w-10 h-10 mx-auto flex items-center justify-center rounded-lg transition-colors group',
                  isActive
                    ? 'bg-primary/15 text-primary border border-primary/25 shadow-xs'
                    : 'text-muted-foreground hover:text-foreground hover:bg-muted/60'
                )}
              >
                <route.icon className="w-4 h-4 shrink-0 transition-transform group-hover:scale-110" />
              </Link>
            );
          }

          return (
            <Link
              key={route.path}
              href={route.path}
              aria-current={isActive ? 'page' : undefined}
              className={cn(
                'relative flex items-center gap-2.5 px-2.5 py-1.5 rounded-lg text-xs font-medium transition-colors group',
                isActive
                  ? 'text-primary'
                  : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
              )}
            >
              {isActive && (
                <motion.div
                  layoutId="sidebar-active"
                  className="absolute inset-0 bg-primary/10 rounded-lg border border-primary/20"
                  initial={false}
                  transition={{
                    type: 'spring',
                    stiffness: 350,
                    damping: 30,
                  }}
                />
              )}
              <route.icon
                className={cn(
                  'w-4 h-4 shrink-0 relative z-10 transition-transform group-hover:scale-105',
                  isActive
                    ? 'text-primary'
                    : 'text-muted-foreground group-hover:text-foreground'
                )}
              />
              <span className="relative z-10 truncate">{route.name}</span>
              {route.path === '/orgs' && pendingInvitations.length > 0 && (
                <span className="relative z-10 ml-auto rounded-full bg-warning-surface border border-warning-border px-1.5 py-0.5 text-[9px] font-semibold text-warning">
                  {pendingInvitations.length}
                </span>
              )}
            </Link>
          );
        })}
      </nav>

      {/* Footer / Auth & Identity */}
      <div
        className={cn(
          'border-t border-border shrink-0 transition-all',
          collapsed
            ? 'p-2 flex flex-col items-center gap-2'
            : 'p-2.5 flex flex-col gap-1.5'
        )}
      >
        {collapsed ? (
          <>
            <Link
              href="/settings"
              title={
                user
                  ? `Account: ${user.email} (${activeOrganization ? activeOrganization.name : 'Personal'}: ${tenantId})`
                  : `Identity: ${apiKey ? 'from API key' : 'anonymous'}`
              }
              className={cn(
                'w-9 h-9 rounded-lg flex items-center justify-center border transition-colors',
                user || apiKey
                  ? 'bg-success-surface border-success-border text-success hover:bg-success-surface'
                  : 'bg-muted/50 border-border/80 text-muted-foreground hover:bg-muted'
              )}
            >
              <Key className="w-4 h-4" />
            </Link>
            {user ? (
              <button
                type="button"
                disabled={signingOut}
                onClick={handleSignOut}
                title="Sign out"
                aria-label="Sign out"
                className="w-9 h-9 rounded-lg flex items-center justify-center border border-border/70 bg-card hover:bg-muted text-muted-foreground hover:text-foreground transition-colors cursor-pointer disabled:opacity-50"
              >
                <LogOut className="w-4 h-4" />
              </button>
            ) : (
              <Link
                href="/login"
                title="Sign in"
                aria-label="Sign in"
                className="w-9 h-9 rounded-lg flex items-center justify-center border border-primary/30 bg-primary/10 text-primary hover:bg-primary/20 transition-colors"
              >
                <LogIn className="w-4 h-4" />
              </Link>
            )}
          </>
        ) : (
          <>
            {user ? (
              <div className="space-y-2 pb-2 border-b border-border/40">
                <div className="flex items-center justify-between text-[11px] gap-2">
                  <div className="truncate text-foreground font-medium">
                    {user.email}
                  </div>
                  <span
                    title={
                      activeOrganization
                        ? `${activeOrganization.name} (${tenantId})`
                        : tenantId || undefined
                    }
                    className="font-mono text-[9px] bg-primary/10 text-primary border border-primary/20 px-1.5 py-0.5 rounded truncate max-w-[96px] shrink-0"
                  >
                    {activeOrganization ? activeOrganization.name : tenantId}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-1.5">
                  <Link
                    href="/settings"
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-border/80 bg-muted/40 hover:bg-muted px-2 py-1.5 text-[11px] font-medium text-foreground transition-colors"
                  >
                    <Key className="w-3 h-3 text-primary" />
                    <span>API Keys</span>
                  </Link>
                  <button
                    type="button"
                    disabled={signingOut}
                    onClick={handleSignOut}
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-border/80 bg-card hover:bg-muted px-2 py-1.5 text-[11px] font-medium text-muted-foreground hover:text-foreground transition-colors cursor-pointer disabled:opacity-50"
                  >
                    <LogOut className="w-3 h-3" />
                    <span>{signingOut ? '...' : 'Sign out'}</span>
                  </button>
                </div>
              </div>
            ) : (
              <div className="space-y-1.5 pb-2 border-b border-border/40">
                <div className="grid grid-cols-2 gap-1.5">
                  <Link
                    href="/login"
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-border/80 bg-card hover:bg-muted px-2 py-1.5 text-[11px] font-medium text-foreground transition-colors"
                  >
                    <LogIn className="w-3 h-3 text-primary" />
                    <span>Sign in</span>
                  </Link>
                  <Link
                    href="/signup"
                    className="inline-flex items-center justify-center gap-1 rounded-lg bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 px-2 py-1.5 text-[11px] font-semibold text-white transition-all"
                  >
                    <UserPlus className="w-3 h-3" />
                    <span>Sign up</span>
                  </Link>
                </div>
              </div>
            )}

            <div className="flex items-center justify-between pt-0.5">
              <span className="text-[11px] font-medium text-muted-foreground flex items-center gap-1.5">
                <Key className="w-3.5 h-3.5" />
                <span>Gateway Key</span>
              </span>
              <span
                className={cn(
                  'font-mono text-[10px] font-semibold px-2 py-0.5 rounded border truncate max-w-[120px]',
                  apiKey
                    ? 'bg-success-surface text-success border-success-border'
                    : 'bg-muted text-muted-foreground border-border/80'
                )}
              >
                {apiKey ? 'configured' : 'anonymous'}
              </span>
            </div>
            <div className="flex items-center justify-between px-0.5 text-[10px] text-muted-foreground">
              <button
                type="button"
                onClick={toggleTheme}
                title="Toggle theme"
                aria-label="Toggle theme"
                className="inline-flex items-center gap-1 transition-colors cursor-pointer hover:text-foreground"
              >
                <Sun className="hidden h-3 w-3 dark:block" aria-hidden="true" />
                <Moon className="block h-3 w-3 dark:hidden" aria-hidden="true" />
                <span className="dark:hidden">Dark</span>
                <span className="hidden dark:inline">Light</span>
              </button>
              <span>Echo Gate v1.0</span>
              <Link
                href="/settings"
                className="hover:text-foreground transition-colors underline underline-offset-2"
              >
                Configure
              </Link>
            </div>
          </>
        )}
      </div>
    </div>
  );

  return (
    <>
      {/* Mobile Drawer (Overlay) */}
      <AnimatePresence>
        {isMobileOpen && (
          <>
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              onClick={() => setMobileOpen(false)}
              className="md:hidden fixed inset-0 bg-background/80 backdrop-blur-xs z-40"
            />
            <motion.aside
              id="app-mobile-navigation"
              initial={{ x: -24, opacity: 0 }}
              animate={{ x: 0, opacity: 1 }}
              exit={{ x: -24, opacity: 0 }}
              transition={{ type: 'spring', damping: 25, stiffness: 280 }}
              className="md:hidden fixed inset-y-0 left-0 z-50 flex w-64 flex-col border-r border-border bg-card shadow-2xl portrait:inset-0 portrait:w-full portrait:border-r-0 portrait:shadow-none"
              aria-label="Navigation menu"
            >
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                className="absolute top-3 right-3 z-10 p-2 rounded-lg bg-card/90 border border-border text-muted-foreground hover:text-foreground hover:bg-muted transition-colors cursor-pointer md:hidden"
                aria-label="Close navigation"
              >
                <X className="w-4 h-4" />
              </button>
              {sidebarContent(false)}
            </motion.aside>
          </>
        )}
      </AnimatePresence>

      {/* Desktop Sidebar (Permanent, in normal document flow, collapsible) */}
      <aside
        className={cn(
          'hidden md:flex flex-col shrink-0 h-full border-r border-border bg-card transition-[width] duration-200 overflow-hidden relative z-30',
          isCollapsed ? 'w-14' : 'w-60'
        )}
      >
        {sidebarContent(isCollapsed)}
      </aside>
    </>
  );
}

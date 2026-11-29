'use client';

import { Theme } from '@radix-ui/themes';
import React, {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useSyncExternalStore,
} from 'react';

export type ThemeMode = 'light' | 'dark';

const STORAGE_KEY = 'echo_gate_theme';
const listeners = new Set<() => void>();

interface ThemeContextValue {
  theme: ThemeMode;
  toggleTheme: () => void;
  setTheme: (theme: ThemeMode) => void;
}

const ThemeContext = createContext<ThemeContextValue | undefined>(undefined);

export function useTheme(): ThemeContextValue {
  const context = useContext(ThemeContext);
  if (!context) {
    throw new Error('useTheme must be used within a ThemeProvider');
  }
  return context;
}

function syncThemeClass(theme: ThemeMode) {
  document.documentElement.classList.toggle('dark', theme === 'dark');
}

function subscribe(onChange: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY) {
      syncThemeClass(getSnapshot());
    }
    onChange();
  };
  listeners.add(onChange);
  window.addEventListener('storage', onStorage);
  return () => {
    listeners.delete(onChange);
    window.removeEventListener('storage', onStorage);
  };
}

function getSnapshot(): ThemeMode {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'light' ? 'light' : 'dark';
  } catch {
    return 'dark';
  }
}

// Hydration must render the same value the server did; React re-reads the
// client snapshot after hydration. The DOM theme never depends on this value:
// layout.tsx applies the stored preference to <html> before paint, and Radix
// Theme inherits from that class.
function getServerSnapshot(): ThemeMode {
  return 'dark';
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const theme = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);

  // layout.tsx applies the stored theme before paint. Re-apply here because
  // React Strict Mode clears attributes it does not own on dev remounts.
  useLayoutEffect(() => {
    syncThemeClass(getSnapshot());
  }, []);

  const setTheme = useCallback((next: ThemeMode) => {
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // ignore
    }
    syncThemeClass(next);
    listeners.forEach((listener) => listener());
  }, []);

  const toggleTheme = useCallback(
    () => setTheme(theme === 'dark' ? 'light' : 'dark'),
    [theme, setTheme]
  );

  return (
    <Theme
      appearance="inherit"
      accentColor="blue"
      radius="medium"
      className="flex-1 flex flex-col min-h-full"
    >
      <ThemeContext.Provider value={{ theme, toggleTheme, setTheme }}>
        {children}
      </ThemeContext.Provider>
    </Theme>
  );
}

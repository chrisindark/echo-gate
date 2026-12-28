'use client';

import React, {
  createContext,
  useCallback,
  useContext,
  useState,
  useSyncExternalStore,
} from 'react';

export type ConsentChoice = 'essential' | 'all';

// 'loading' distinguishes SSR / pre-hydration from an explicit unset value (null)
// so returning visitors never see a banner flash and analytics never load before opt-in.
type StoredConsent = ConsentChoice | null | 'loading';

const STORAGE_KEY = 'echo_gate_cookie_consent';
const listeners = new Set<() => void>();
let memoryFallback: ConsentChoice | null = null;

interface ConsentContextValue {
  consent: ConsentChoice | null;
  isHydrated: boolean;
  isPreferencesOpen: boolean;
  setConsent: (choice: ConsentChoice) => void;
  openPreferences: () => void;
  closePreferences: () => void;
}

const ConsentContext = createContext<ConsentContextValue | undefined>(undefined);

export function useConsent(): ConsentContextValue {
  const context = useContext(ConsentContext);
  if (!context) {
    throw new Error('useConsent must be used within a ConsentProvider');
  }
  return context;
}

function subscribe(onChange: () => void) {
  const onStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY || event.key === null) {
      onChange();
    }
  };
  listeners.add(onChange);
  window.addEventListener('storage', onStorage);
  return () => {
    listeners.delete(onChange);
    window.removeEventListener('storage', onStorage);
  };
}

function getSnapshot(): StoredConsent {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === 'essential' || raw === 'all') {
      return raw;
    }
    return memoryFallback;
  } catch {
    return memoryFallback;
  }
}

function getServerSnapshot(): StoredConsent {
  return 'loading';
}

export function ConsentProvider({ children }: { children: React.ReactNode }) {
  const stored = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  const [isPreferencesOpen, setIsPreferencesOpen] = useState(false);

  const setConsent = useCallback((choice: ConsentChoice) => {
    try {
      localStorage.setItem(STORAGE_KEY, choice);
      memoryFallback = null;
    } catch {
      // Storage may be blocked; memoryFallback keeps the choice for this session.
      memoryFallback = choice;
    }
    setIsPreferencesOpen(false);
    listeners.forEach((listener) => listener());
  }, []);

  const openPreferences = useCallback(() => {
    setIsPreferencesOpen(true);
  }, []);

  const closePreferences = useCallback(() => {
    setIsPreferencesOpen(false);
  }, []);

  const isHydrated = stored !== 'loading';
  const consent: ConsentChoice | null =
    stored === 'essential' || stored === 'all' ? stored : null;

  return (
    <ConsentContext.Provider
      value={{
        consent,
        isHydrated,
        isPreferencesOpen,
        setConsent,
        openPreferences,
        closePreferences,
      }}
    >
      {children}
    </ConsentContext.Provider>
  );
}

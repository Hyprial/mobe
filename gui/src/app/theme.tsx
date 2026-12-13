/**
 * Decision record (GUI rework F, 2026-12-08):
 * - Three-way theme (D8): light, dark, or follow the system. The toolbar moon/sun button and 用户设置 → 外观 read
 *   and write the same provider, so they never disagree.
 * - The choice is a per-browser display convenience, kept in localStorage under `mobe.theme`; it is not account
 *   data and is never sent to the daemon. An unknown stored value falls back to `system`.
 * - The resolved theme is written to <html> as data-theme, the `.dark` class (shadcn convention) and
 *   color-scheme, so mobe-v5.css switches every token at once. The system query is only watched while the
 *   preference is `system`.
 * - The toolbar toggle flips what is on screen and records it as an explicit choice.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';

export type ThemePreference = 'light' | 'dark' | 'system';
export type ResolvedTheme = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'mobe.theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';

export interface ThemeApi {
  readonly preference: ThemePreference;
  readonly resolved: ResolvedTheme;
  readonly setPreference: (preference: ThemePreference) => void;
  readonly toggle: () => void;
}

const ThemeContext = createContext<ThemeApi | null>(null);

function systemQuery(): MediaQueryList | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null;
  return window.matchMedia(DARK_QUERY);
}

function readStored(): ThemePreference {
  try {
    const value = window.localStorage.getItem(THEME_STORAGE_KEY);
    return value === 'light' || value === 'dark' || value === 'system' ? value : 'system';
  } catch {
    return 'system';
  }
}

function writeStored(preference: ThemePreference): void {
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, preference);
  } catch {
    return;
  }
}

function applyToDocument(resolved: ResolvedTheme): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.dataset.theme = resolved;
  root.classList.toggle('dark', resolved === 'dark');
  root.style.colorScheme = resolved;
}

export function ThemeProvider({ children }: { readonly children: ReactNode }) {
  const [preference, setPreferenceState] = useState<ThemePreference>(readStored);
  const [systemDark, setSystemDark] = useState<boolean>(() => systemQuery()?.matches ?? false);

  useEffect(() => {
    if (preference !== 'system') return undefined;
    const query = systemQuery();
    if (!query) return undefined;
    setSystemDark(query.matches);
    const onChange = (event: { matches: boolean }) => setSystemDark(event.matches);
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, [preference]);

  const resolved: ResolvedTheme = preference === 'system' ? (systemDark ? 'dark' : 'light') : preference;

  useEffect(() => {
    applyToDocument(resolved);
  }, [resolved]);

  const setPreference = useCallback((next: ThemePreference) => {
    writeStored(next);
    setPreferenceState(next);
  }, []);

  const toggle = useCallback(() => {
    setPreference(resolved === 'dark' ? 'light' : 'dark');
  }, [resolved, setPreference]);

  const api = useMemo<ThemeApi>(() => ({ preference, resolved, setPreference, toggle }), [preference, resolved, setPreference, toggle]);
  return <ThemeContext.Provider value={api}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeApi {
  const api = useContext(ThemeContext);
  if (!api) throw new Error('useTheme must be used inside ThemeProvider');
  return api;
}

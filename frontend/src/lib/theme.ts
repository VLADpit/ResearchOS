/**
 * Theme management (Task 07.6.1): light/dark/system stored in localStorage
 * and applied as `data-theme` on <html>, which switches the semantic token
 * layer in styles/tokens.css. "system" resolves against the OS preference;
 * the resolved value is recomputed whenever the setting is changed here.
 */

export type ThemeMode = 'system' | 'light' | 'dark';
export type ResolvedTheme = 'light' | 'dark';

const STORAGE_KEY = 'researchos.theme';

export function getThemeMode(): ThemeMode {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === 'light' || stored === 'dark' || stored === 'system') {
      return stored;
    }
  } catch {
    // Private-mode / storage failures degrade to the default theme.
  }
  return 'light';
}

/** Resolve the effective theme for a mode against the OS preference. */
export function resolveThemeMode(mode: ThemeMode): ResolvedTheme {
  if (mode === 'system') {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  return mode;
}

export function applyThemeMode(mode: ThemeMode): ResolvedTheme {
  const resolved = resolveThemeMode(mode);
  document.documentElement.dataset.theme = resolved;
  return resolved;
}

export function setThemeMode(mode: ThemeMode): ResolvedTheme {
  try {
    window.localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    // The theme still applies for this session even if persistence fails.
  }
  return applyThemeMode(mode);
}

/** Call once before the first render so the correct theme paints immediately. */
export function initTheme(): void {
  applyThemeMode(getThemeMode());
}
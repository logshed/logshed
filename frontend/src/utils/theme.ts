/**
 * The colour theme, chosen per browser (Settings > Application > Appearance): Dark (the default),
 * Light, or Follow the device (the system's light or dark setting, followed while the page is open).
 * The chosen theme is data-theme on <html>, which index.css reads. public/theme-boot.js sets it
 * before the app loads, from the same stored choice, so a light page does not open dark first.
 */
import { readBrowserPref, writeBrowserPref } from './browserPrefs';

export type ThemeChoice = 'dark' | 'light' | 'system';
export type Theme = 'dark' | 'light';

/** Stored as logshed.theme; public/theme-boot.js reads the same key. */
export const THEME_PREF_KEY = 'theme';
export const DEFAULT_THEME_CHOICE: ThemeChoice = 'dark';
const DEVICE_LIGHT_QUERY = '(prefers-color-scheme: light)';

function parseThemeChoice(value: unknown): ThemeChoice | null {
  return value === 'dark' || value === 'light' || value === 'system' ? value : null;
}

// A choice saved on this page that storage did not keep (blocked or full): it still holds until the
// page is reloaded, as the other browser prefs do
let unstoredChoice: ThemeChoice | null = null;
// The saved choice as this page last knew it, since another tab's storage event comes after the change
let knownSaved: ThemeChoice = DEFAULT_THEME_CHOICE;

/** This browser's saved choice, or Dark when none is saved. */
export function readThemeChoice(): ThemeChoice {
  return unstoredChoice ?? readBrowserPref(THEME_PREF_KEY, parseThemeChoice) ?? DEFAULT_THEME_CHOICE;
}

export function writeThemeChoice(choice: ThemeChoice): void {
  writeBrowserPref(THEME_PREF_KEY, choice);
  unstoredChoice = null;
  unstoredChoice = readThemeChoice() === choice ? null : choice;
  knownSaved = choice;
}

function deviceQuery(): MediaQueryList | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null;
  return window.matchMedia(DEVICE_LIGHT_QUERY);
}

/** The theme a choice shows now: Follow the device is light only when the device asks for light. */
export function resolveTheme(choice: ThemeChoice): Theme {
  if (choice !== 'system') return choice;
  return deviceQuery()?.matches ? 'light' : 'dark';
}

let shownChoice: ThemeChoice = DEFAULT_THEME_CHOICE;
let followedQuery: MediaQueryList | null = null;
let followingOtherTabs = false;
type SavedThemeListener = (saved: ThemeChoice, previous: ThemeChoice) => void;
const savedThemeListeners = new Set<SavedThemeListener>();

function setThemeAttribute(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
}

function onDeviceChange(): void {
  if (shownChoice === 'system') setThemeAttribute(resolveTheme('system'));
}

/**
 * Shows choice on the page now (Save stores it separately, so the Appearance card can preview a
 * choice and put the saved one back). Follow the device keeps listening for the device's setting.
 */
export function applyTheme(choice: ThemeChoice): void {
  shownChoice = choice;
  if (choice === 'system' && !followedQuery) {
    followedQuery = deviceQuery();
    followedQuery?.addEventListener('change', onDeviceChange);
  } else if (choice !== 'system' && followedQuery) {
    followedQuery.removeEventListener('change', onDeviceChange);
    followedQuery = null;
  }
  setThemeAttribute(resolveTheme(choice));
}

/** Shows this browser's saved choice again (after a preview is discarded). */
export function applySavedTheme(): void {
  applyTheme(readThemeChoice());
}

/**
 * Calls listener with the new and the old choice when another tab of this browser saves a theme
 * (the Appearance card keeps its own preview). Returns the function that stops listening.
 */
export function onSavedThemeChange(listener: SavedThemeListener): () => void {
  savedThemeListeners.add(listener);
  return () => {
    savedThemeListeners.delete(listener);
  };
}

function onStorage(event: StorageEvent): void {
  if (event.key !== `logshed.${THEME_PREF_KEY}` && event.key !== null) return;
  const previous = knownSaved;
  unstoredChoice = null;
  const saved = readThemeChoice();
  knownSaved = saved;
  if (saved === previous) return;
  // A page showing the saved theme follows the other tab; a preview stays until it is saved or discarded
  if (shownChoice === previous) applyTheme(saved);
  savedThemeListeners.forEach((listener) => listener(saved, previous));
}

/** Shows the saved choice at start-up and follows a theme saved later in another tab of this browser. */
export function startTheme(): void {
  knownSaved = readThemeChoice();
  applySavedTheme();
  if (!followingOtherTabs && typeof window !== 'undefined') {
    followingOtherTabs = true;
    window.addEventListener('storage', onStorage);
  }
}

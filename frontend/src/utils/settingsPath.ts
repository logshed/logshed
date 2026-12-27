/**
 * Whether an address belongs to Settings: its own pages, and the older /sources and /aliases, which
 * open its Sources sub-tab. App.tsx picks the page by it and SettingsPanel.tsx its sub-tab, so both
 * agree on which of them asks about unsaved edits.
 */
export function isSettingsPath(pathname: string): boolean {
  return /^\/(settings|sources|aliases)(\/|$)/i.test(pathname);
}

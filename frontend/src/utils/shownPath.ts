/**
 * The path of the sub-tab a page is showing (Storage's /storage/insights), so the unsaved changes
 * guard in App.tsx can put it back when it holds a navigation back: tabToPath gives only the page's
 * own path, which would switch the page to its first sub-tab.
 */
let shown: string | null = null;

export function setShownPath(path: string | null): void {
  shown = path;
}

export function shownPath(): string | null {
  return shown;
}

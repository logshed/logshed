/**
 * Reloads the page. A function of its own so tests can spy on it: the test runner's DOM does not
 * let tests replace window.location.
 */
export function reloadPage(): void {
  window.location.reload();
}

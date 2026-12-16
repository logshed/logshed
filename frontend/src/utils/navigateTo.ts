/**
 * Sends the browser to another address (a full page load). A function of its own so tests can spy
 * on it: the test runner's DOM does not let tests replace window.location.
 */
export function navigateTo(url: string): void {
  window.location.assign(url);
}

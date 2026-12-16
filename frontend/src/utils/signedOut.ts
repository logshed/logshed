/**
 * Set by Sign out, so the login page does not send the browser straight back to the identity
 * provider (OIDC_AUTO_REDIRECT) in this tab. It stays until the next sign-in: Sign out shows the
 * login page once before reloading, and a flag used up by that first render would let the
 * reloaded page redirect.
 */
const SIGNED_OUT_KEY = 'logshed.signedOut';

/** sessionStorage can throw (storage turned off, some private modes): a failure only loses the flag. */
function storage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

function attempt<T>(fn: (s: Storage) => T, fallback: T): T {
  const s = storage();
  if (!s) return fallback;
  try {
    return fn(s);
  } catch {
    return fallback;
  }
}

export function markSignedOut(): void {
  attempt((s) => s.setItem(SIGNED_OUT_KEY, '1'), undefined);
}

export function isSignedOut(): boolean {
  return attempt((s) => s.getItem(SIGNED_OUT_KEY) !== null, false);
}

const AUTO_REDIRECT_KEY = 'logshed.oidcAutoRedirectAt';
/** One automatic redirect per minute: a sign-in that comes back without a session (a cookie the browser
 * refused) would otherwise loop through the provider's single sign-on without a word. */
export const AUTO_REDIRECT_PAUSE_MS = 60_000;

/** Note an automatic redirect; false when one already happened in the last minute. */
export function takeAutoRedirect(now: number = Date.now()): boolean {
  // Without storage the pause cannot be kept, so no automatic redirect (it could loop)
  return attempt((s) => {
    const last = Number(s.getItem(AUTO_REDIRECT_KEY) ?? 0);
    if (now - last < AUTO_REDIRECT_PAUSE_MS) return false;
    s.setItem(AUTO_REDIRECT_KEY, String(now));
    return true;
  }, false);
}

/** After a sign-in: the next sign-out shows the login page again, and the redirect pause starts over. */
export function clearSignedOut(): void {
  attempt((s) => {
    s.removeItem(SIGNED_OUT_KEY);
    s.removeItem(AUTO_REDIRECT_KEY);
  }, undefined);
}

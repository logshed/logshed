import React, { createContext, useContext, useEffect, useState, useCallback, useRef } from 'react';
import { getAuthStatus, loginAdmin, logoutAdmin, setupAdmin } from '../api/auth.ts';
import { reloadPage } from '../utils/reloadPage.ts';
import { clearSignedOut, markSignedOut } from '../utils/signedOut.ts';
import type { OIDCStatus } from '../types.ts';

interface AuthContextType {
  isAuthenticated: boolean;
  setupRequired: boolean;
  isLoading: boolean;
  error: string | null;
  /** False while OIDC_DISABLE_PASSWORD_LOGIN turns password sign-in off. */
  passwordLoginEnabled: boolean;
  /** Single sign-on through an OpenID Connect provider, as the server offers it. */
  oidc: OIDCStatus;
  login: (password: string) => Promise<void>;
  setup: (password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshAuth: () => Promise<void>;
}

/**
 * Delays before asking again when the status check gets no answer at all (a phone waking from
 * sleep can fail its first requests for a few seconds). An HTTP answer, even an error, is final.
 * Retries stop once the delays' total (15 s) has passed since the first attempt; coming back
 * online or to the front asks at once without using up that time.
 */
export const AUTH_RETRY_DELAYS_MS = [1000, 2000, 4000, 8000];
const AUTH_RETRY_WINDOW_MS = AUTH_RETRY_DELAYS_MS.reduce((sum, ms) => sum + ms, 0);

/** Wait `ms`, or less if the browser comes back online or the page becomes visible. */
function waitForRetry(ms: number): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      window.removeEventListener('online', done);
      document.removeEventListener('visibilitychange', onVisible);
      resolve();
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') done();
    };
    const timer = setTimeout(done, ms);
    window.addEventListener('online', done);
    document.addEventListener('visibilitychange', onVisible);
  });
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

const OIDC_OFF: OIDCStatus = { enabled: false, provider_name: '', auto_redirect: false };

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [isAuthenticated, setIsAuthenticated] = useState<boolean>(false);
  const [setupRequired, setSetupRequired] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [passwordLoginEnabled, setPasswordLoginEnabled] = useState<boolean>(true);
  const [oidc, setOidc] = useState<OIDCStatus>(OIDC_OFF);

  // Raised by each check and on unmount, so a check still waiting to retry stops
  const checksRef = useRef({ generation: 0 });

  const refreshAuth = useCallback(async () => {
    const checks = checksRef.current;
    const generation = ++checks.generation;
    setIsLoading(true);
    setError(null);
    const deadline = Date.now() + AUTH_RETRY_WINDOW_MS;
    for (let attempt = 0; ; attempt++) {
      try {
        const status = await getAuthStatus();
        if (generation !== checks.generation) return;
        setIsAuthenticated(status.authenticated);
        if (status.authenticated) clearSignedOut();
        setSetupRequired(status.setup_required);
        setPasswordLoginEnabled(status.password_login_enabled ?? true);
        setOidc(status.oidc ?? OIDC_OFF);
        setIsLoading(false);
        return;
      } catch (err: any) {
        if (generation !== checks.generation) return;
        // fetch rejects with a TypeError when no answer came (offline, or a connection the
        // browser kept through sleep has gone): ask again, still showing "Loading LogShed..."
        const remaining = deadline - Date.now();
        if (err instanceof TypeError && remaining > 0) {
          console.warn('Auth status check got no answer, retrying', err);
          const delay = AUTH_RETRY_DELAYS_MS[Math.min(attempt, AUTH_RETRY_DELAYS_MS.length - 1)];
          await waitForRetry(Math.min(delay, remaining));
          if (generation !== checks.generation) return;
          continue;
        }
        console.error('Failed to fetch auth status', err);
        setError(err.message || 'Failed to check authentication status.');
        setIsLoading(false);
        return;
      }
    }
  }, []);

  useEffect(() => {
    refreshAuth();
    const checks = checksRef.current;
    return () => {
      checks.generation++;
    };
  }, [refreshAuth]);

  useEffect(() => {
    const handleUnauthorized = (e: Event) => {
      const customEvent = e as CustomEvent<{ message?: string }>;
      setIsAuthenticated(false);
      if (customEvent.detail?.message) {
        setError(customEvent.detail.message);
      }
    };
    window.addEventListener('logshed:unauthorized', handleUnauthorized);
    return () => window.removeEventListener('logshed:unauthorized', handleUnauthorized);
  }, []);

  const login = async (password: string) => {
    setError(null);
    try {
      await loginAdmin(password);
      clearSignedOut();
      setIsAuthenticated(true);
      setSetupRequired(false);
    } catch (err: any) {
      setError(err.message || 'Login failed.');
      throw err;
    }
  };

  const setup = async (password: string) => {
    setError(null);
    try {
      await setupAdmin(password);
      setIsAuthenticated(true);
      setSetupRequired(false);
    } catch (err: any) {
      setError(err.message || 'Setup failed.');
      throw err;
    }
  };

  const logout = async () => {
    try {
      await logoutAdmin();
    } finally {
      markSignedOut();
      setIsAuthenticated(false);
      reloadPage();
    }
  };

  return (
    <AuthContext.Provider
      value={{
        isAuthenticated,
        setupRequired,
        isLoading,
        error,
        passwordLoginEnabled,
        oidc,
        login,
        setup,
        logout,
        refreshAuth,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = (): AuthContextType => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};

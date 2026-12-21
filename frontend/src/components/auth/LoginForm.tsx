import React, { useState, useRef, useEffect } from 'react';
import { Lock, AlertCircle, CheckCircle2, KeyRound, Info } from 'lucide-react';
import { Button } from '../common/Button.tsx';
import { TextField } from '../common/Field.tsx';
import { LogShedLogo } from '../common/LogShedLogo.tsx';
import { useAuth } from '../../context/AuthContext.tsx';
import { navigateTo } from '../../utils/navigateTo.ts';
import { clearSignedOut, isSignedOut, takeAutoRedirect } from '../../utils/signedOut.ts';

export const OIDC_LOGIN_PATH = '/api/auth/oidc/login';

/** What the login page says for each `oidc_error` the sign-in routes send back (details are in LogShed's log). */
export const OIDC_ERROR_MESSAGES: Record<string, string> = {
  disabled: 'Single sign-on is not set up on this LogShed.',
  state: 'The sign-in took too long, or was started in another tab or at another address. Please try again.',
  provider_denied: 'The identity provider did not sign you in.',
  provider_error: "The identity provider sent an answer LogShed could not use. LogShed's log has the details.",
  provider_config: "The identity provider's settings could not be used. LogShed's log has the details.",
  unreachable: "LogShed could not reach the identity provider. Try again, or check LogShed's log.",
  tls_hybrid_only:
    'LogShed could not reach the identity provider: TLS_HYBRID_ONLY is on, and the provider (or its proxy) does not offer X25519MLKEM768.',
  token_invalid: "The identity provider's sign-in could not be verified. LogShed's log has the details.",
  group_missing:
    "The identity provider did not say which groups you are in, so LogShed could not check them. LogShed's log has the details.",
  group_denied: 'Your account is not in a group allowed to use LogShed.',
  rate_limited: 'Too many sign-in attempts from this address. Please wait a minute and try again.',
};
const OIDC_ERROR_FALLBACK = "Single sign-on failed. LogShed's log has the details.";

/** Reads the sign-in error and the local=1 switch (an effect removes the error from the address bar). */
function readLoginParams(): { oidcError: string | null; local: boolean } {
  if (typeof window === 'undefined') return { oidcError: null, local: false };
  const params = new URL(window.location.href).searchParams;
  const code = params.get('oidc_error');
  const local = params.get('local') === '1';
  // Own keys only: the code comes from the address bar, and __proto__ or constructor would find the
  // object's inherited members
  const message = code !== null && Object.hasOwn(OIDC_ERROR_MESSAGES, code) ? OIDC_ERROR_MESSAGES[code] : null;
  return { oidcError: code === null ? null : message ?? OIDC_ERROR_FALLBACK, local };
}

interface LoginFormProps {
  /** Shown above the form, for a screen that asks for sign-in first (recovery mode). */
  notice?: React.ReactNode;
}

export const LoginForm: React.FC<LoginFormProps> = ({ notice }) => {
  const { login, error: authError, passwordLoginEnabled = true, oidc } = useAuth();
  const [{ oidcError, local }] = useState(readLoginParams);
  // Outside the state initializer, which React may call twice: a reload should not show the error again
  useEffect(() => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('oidc_error')) return;
    url.searchParams.delete('oidc_error');
    window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
  }, []);
  const [signedOut] = useState(isSignedOut);
  const oidcEnabled = !!oidc?.enabled;
  const providerName = oidc?.provider_name || 'Single Sign-On';
  // The recovery and legacy-logs screens pass a notice, and sign in with the admin password only.
  const recoveryScreen = !!notice;
  const showPasswordForm = passwordLoginEnabled || recoveryScreen;
  const [password, setPassword] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const passwordInputRef = useRef<HTMLInputElement>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(() => {
    if (typeof window === 'undefined') return null;
    try {
      const notice = sessionStorage.getItem('login_notice');
      if (notice) {
        sessionStorage.removeItem('login_notice');
        return notice;
      }
    } catch {
      // Storage turned off: there is no notice to show
    }
    return null;
  });

  // OIDC_AUTO_REDIRECT: go straight to the provider, unless there is something to read here first
  // (an error, a notice) or the visitor asked for this page (local=1, or signed out in this tab).
  const autoRedirect =
    oidcEnabled && !!oidc?.auto_redirect && !recoveryScreen && !oidcError && !local && !signedOut && !authError && !noticeMsg;
  useEffect(() => {
    if (autoRedirect && takeAutoRedirect()) navigateTo(OIDC_LOGIN_PATH);
  }, [autoRedirect]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!password.trim()) return;

    try {
      setIsLoading(true);
      setErrorMsg(null);
      setNoticeMsg(null);
      await login(password);
    } catch (err: any) {
      setErrorMsg(err.message || 'Login failed. Please check your password.');
      setTimeout(() => {
        passwordInputRef.current?.focus();
        passwordInputRef.current?.select();
      }, 0);
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <main className="min-h-screen bg-canvas flex flex-col items-center justify-center p-4">
      <div className="w-full max-w-md bg-surface border border-line rounded-xl p-8 shadow-2xl">
        {/* Brand Header */}
        <div className="flex flex-col items-center mb-6">
          <div className="w-12 h-12 rounded-xl bg-raised border border-line flex items-center justify-center mb-3">
            <LogShedLogo className="w-7 h-7 text-accent-600" />
          </div>
          <h1 className="text-xl font-bold text-fg-strong tracking-[-0.02em]">LogShed</h1>
          <p className="text-xs text-fg-muted mt-1">All your homelab logs. One container.</p>
        </div>

        {notice && <div className="mb-4">{notice}</div>}

        {noticeMsg && (
          <div className="mb-4 p-3 bg-success-950/60 border border-success-800 rounded-lg flex items-start gap-x-2 text-xs text-success-300">
            <CheckCircle2 className="w-4 h-4 text-success-400 shrink-0 mt-0.5" />
            <span>{noticeMsg}</span>
          </div>
        )}

        {(errorMsg || oidcError || (!noticeMsg && authError)) && (
          <div role="alert" className="mb-4 p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-x-2 text-xs text-danger-300">
            <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
            <span>{errorMsg || oidcError || authError}</span>
          </div>
        )}

        {recoveryScreen && !oidcEnabled && oidc?.provider_name && (
          <p className="mb-4 flex items-start gap-x-2 text-xs text-fg-muted">
            <Info className="w-4 h-4 shrink-0 mt-0.5" />
            <span>Sign-in with {oidc.provider_name} is not available on this screen: use the admin password.</span>
          </p>
        )}

        {oidcEnabled && !recoveryScreen && (
          <div className={showPasswordForm ? 'mb-4' : undefined}>
            <Button
              type="button"
              variant={showPasswordForm ? 'secondary' : 'primary'}
              size="lg"
              className="w-full"
              onClick={() => {
                clearSignedOut();
                navigateTo(OIDC_LOGIN_PATH);
              }}
            >
              <KeyRound className="w-4 h-4" />
              <span>{`Sign in with ${providerName}`}</span>
            </Button>
            {showPasswordForm && (
              <div className="mt-4 flex items-center gap-x-3 text-xs text-fg-muted" aria-hidden="true">
                <span className="h-px flex-1 bg-line" />
                <span>or</span>
                <span className="h-px flex-1 bg-line" />
              </div>
            )}
          </div>
        )}

        {showPasswordForm && (
        <form onSubmit={handleSubmit} className="space-y-4">
          <TextField
            id="login-password"
            label="Admin Password"
            ref={passwordInputRef}
            type="password"
            fieldSize="lg"
            mono
            leadingIcon={<Lock className="w-4 h-4" />}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Enter password..."
            required
            autoFocus={!oidcEnabled || recoveryScreen}
          />

          <Button
            type="submit"
            variant="primary"
            size="lg"
            disabled={isLoading || !password.trim()}
            className="w-full"
          >
            {isLoading ? (
              <span>Authenticating...</span>
            ) : (
              <>
                <Lock className="w-4 h-4" />
                <span>Sign In to Console</span>
              </>
            )}
          </Button>
        </form>
        )}
      </div>
    </main>
  );
};

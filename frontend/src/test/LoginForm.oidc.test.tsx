import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { LoginForm, OIDC_ERROR_MESSAGES } from '../components/auth/LoginForm.tsx';
import * as navigateModule from '../utils/navigateTo.ts';
import { markSignedOut } from '../utils/signedOut.ts';
import type { OIDCStatus } from '../types.ts';

let mockAuth: { passwordLoginEnabled: boolean; oidc: OIDCStatus; error: string | null };

vi.mock('../context/AuthContext.tsx', () => ({
  useAuth: () => ({ login: vi.fn(), ...mockAuth }),
}));

const sso = (overrides: Partial<OIDCStatus> = {}): OIDCStatus => ({
  enabled: true,
  provider_name: 'Authelia',
  auto_redirect: false,
  ...overrides,
});

describe('LoginForm with single sign-on', () => {
  let navigate: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    mockAuth = { passwordLoginEnabled: true, oidc: sso(), error: null };
    sessionStorage.clear();
    window.history.replaceState(null, '', '/');
    navigate = vi.spyOn(navigateModule, 'navigateTo').mockImplementation(() => undefined);
  });

  afterEach(() => {
    navigate.mockRestore();
    window.history.replaceState(null, '', '/');
  });

  it('offers the provider beside the password form', () => {
    render(<LoginForm />);
    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Authelia' }));
    expect(navigate).toHaveBeenCalledWith('/api/auth/oidc/login');
    expect(screen.getByPlaceholderText('Enter password...')).toBeInTheDocument();
  });

  it('shows no provider button when single sign-on is off', () => {
    mockAuth.oidc = { enabled: false, provider_name: '', auto_redirect: false };
    render(<LoginForm />);
    expect(screen.queryByRole('button', { name: /Sign in with/ })).not.toBeInTheDocument();
  });

  it('hides the password form when password sign-in is off', () => {
    mockAuth.passwordLoginEnabled = false;
    render(<LoginForm />);
    expect(screen.getByRole('button', { name: 'Sign in with Authelia' })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('Enter password...')).not.toBeInTheDocument();
  });

  it('keeps the password form on the recovery screens and says why single sign-on is missing', () => {
    // The server offers no single sign-on there but still names the provider
    mockAuth.passwordLoginEnabled = true;
    mockAuth.oidc = { enabled: false, provider_name: 'Authelia', auto_redirect: false };
    render(<LoginForm notice={<p>Upgrade failed</p>} />);
    expect(screen.getByPlaceholderText('Enter password...')).toBeInTheDocument();
    expect(screen.getByText(/Sign-in with Authelia is not available on this screen/)).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
  });

  it('shows the message for an error sent back by the sign-in and removes it from the address', () => {
    window.history.replaceState(null, '', '/?oidc_error=group_denied');
    render(<LoginForm />);
    expect(screen.getByRole('alert')).toHaveTextContent(OIDC_ERROR_MESSAGES.group_denied);
    expect(window.location.search).toBe('');
  });

  it('shows a general message for an unknown error code', () => {
    window.history.replaceState(null, '', '/?oidc_error=whatever');
    render(<LoginForm />);
    expect(screen.getByRole('alert')).toHaveTextContent("Single sign-on failed. LogShed's log has the details.");
  });

  it.each(['__proto__', 'constructor', 'toString'])(
    'shows the general message for the code %s, which names no message of its own',
    (code) => {
      mockAuth.oidc = sso({ auto_redirect: true });
      window.history.replaceState(null, '', `/?oidc_error=${code}`);
      render(<LoginForm />);
      expect(screen.getByRole('alert')).toHaveTextContent("Single sign-on failed. LogShed's log has the details.");
      expect(window.location.search).toBe('');
      expect(navigate).not.toHaveBeenCalled();
    },
  );

  describe('automatic redirect', () => {
    beforeEach(() => {
      mockAuth.oidc = sso({ auto_redirect: true });
    });

    it('sends a signed-out visitor straight to the provider', () => {
      render(<LoginForm />);
      expect(navigate).toHaveBeenCalledWith('/api/auth/oidc/login');
      // Enabled, so a page restored by the Back button still has a way on
      expect(screen.getByRole('button', { name: 'Sign in with Authelia' })).toBeEnabled();
    });

    it('redirects once a minute at most, so a sign-in that returns without a session cannot loop', () => {
      const first = render(<LoginForm />);
      first.unmount();
      render(<LoginForm />);
      expect(navigate).toHaveBeenCalledTimes(1);
      expect(screen.getByRole('button', { name: 'Sign in with Authelia' })).toBeEnabled();
    });

    it('stops for an error sent back by the provider, so it cannot loop', () => {
      window.history.replaceState(null, '', '/?oidc_error=unreachable');
      render(<LoginForm />);
      expect(navigate).not.toHaveBeenCalled();
      expect(screen.getByRole('alert')).toHaveTextContent(OIDC_ERROR_MESSAGES.unreachable);
    });

    it('stops for local=1', () => {
      window.history.replaceState(null, '', '/?local=1');
      render(<LoginForm />);
      expect(navigate).not.toHaveBeenCalled();
      expect(screen.getByRole('button', { name: 'Sign in with Authelia' })).toBeEnabled();
    });

    it('stops after sign-out in this tab, also on the page after the reload, until the button is used', () => {
      sessionStorage.setItem('logshed.signedOut', '1');
      const first = render(<LoginForm />);
      first.unmount();
      render(<LoginForm />);
      expect(navigate).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Sign in with Authelia' }));
      expect(navigate).toHaveBeenCalledWith('/api/auth/oidc/login');
      expect(sessionStorage.getItem('logshed.signedOut')).toBeNull();
    });

    it('stops while a session message is shown', () => {
      mockAuth.error = 'Your session has expired. Please log in again.';
      render(<LoginForm />);
      expect(navigate).not.toHaveBeenCalled();
    });

    it('does not run on the recovery screens', () => {
      render(<LoginForm notice={<p>Upgrade failed</p>} />);
      expect(navigate).not.toHaveBeenCalled();
    });

    it('keeps the error under StrictMode, which calls state initializers twice', () => {
      window.history.replaceState(null, '', '/?oidc_error=group_denied');
      render(
        <React.StrictMode>
          <LoginForm />
        </React.StrictMode>,
      );
      expect(screen.getByRole('alert')).toHaveTextContent(OIDC_ERROR_MESSAGES.group_denied);
      expect(navigate).not.toHaveBeenCalled();
      expect(window.location.search).toBe('');
    });

    it('does not redirect, and does not crash, when session storage throws', () => {
      const get = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new DOMException('denied', 'SecurityError');
      });
      const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new DOMException('denied', 'SecurityError');
      });
      try {
        render(<LoginForm />);
        expect(navigate).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: 'Sign in with Authelia' })).toBeEnabled();
        expect(() => markSignedOut()).not.toThrow();
      } finally {
        get.mockRestore();
        set.mockRestore();
      }
    });
  });
});

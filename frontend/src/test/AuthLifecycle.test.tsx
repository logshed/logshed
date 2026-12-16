import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach, type MockInstance } from 'vitest';
import { AuthProvider, useAuth, AUTH_RETRY_DELAYS_MS } from '../context/AuthContext.tsx';
import { SetupModal } from '../components/auth/SetupModal.tsx';
import { LoginForm } from '../components/auth/LoginForm.tsx';
import { apiFetch, apiFetchBlob, toApiError, ApiError } from '../api/client.ts';
import * as reloadModule from '../utils/reloadPage.ts';
import * as navigateModule from '../utils/navigateTo.ts';

// The real AuthProvider, SetupModal and LoginForm, with only fetch replaced. Gate picks the
// screen the way App does: setup, then sign-in, then the console.
function Gate() {
  const { isLoading, setupRequired, isAuthenticated, logout } = useAuth();
  if (isLoading) return <p>Loading</p>;
  if (setupRequired) return <SetupModal />;
  if (!isAuthenticated) return <LoginForm />;
  return (
    <div>
      <p>Console</p>
      <button onClick={() => apiFetch('/api/logs').catch(() => undefined)}>Load logs</button>
      <button onClick={() => logout().catch(() => undefined)}>Sign out</button>
    </div>
  );
}

type Route = { status: number; body?: unknown; text?: string };

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

/** Stub fetch with one answer per "METHOD path"; returns the mock to inspect calls. */
function stubFetch(routes: Record<string, Route | Route[]>) {
  const queues: Record<string, Route[]> = {};
  for (const [key, value] of Object.entries(routes)) queues[key] = Array.isArray(value) ? [...value] : [value];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = `${(init?.method || 'GET').toUpperCase()} ${String(input)}`;
    const queue = queues[key];
    if (!queue || queue.length === 0) throw new Error(`unexpected request ${key}`);
    const route = queue.length > 1 ? queue.shift()! : queue[0];
    if (route.text !== undefined) return new Response(route.text, { status: route.status });
    return json(route.status, route.body ?? {});
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderApp() {
  return render(
    <AuthProvider>
      <Gate />
    </AuthProvider>
  );
}

let reload: MockInstance<typeof reloadModule.reloadPage>;

beforeEach(() => {
  reload = vi.spyOn(reloadModule, 'reloadPage').mockImplementation(() => {});
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  reload.mockRestore();
});

describe('Sign-in lifecycle (AuthProvider)', () => {
  it('shows first-run setup, refuses a short or mismatched password, and signs in after setup', async () => {
    const fetchMock = stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: false, setup_required: true } },
      'POST /api/auth/setup': { status: 200, body: { status: 'ok' } },
    });
    renderApp();

    expect(await screen.findByText('FIRST-RUN ADMIN SETUP')).toBeInTheDocument();
    const [password, confirm] = [
      screen.getByPlaceholderText('Enter new master password...'),
      screen.getByPlaceholderText('Confirm master password...'),
    ];
    const submit = screen.getByRole('button', { name: /Set Up Admin & Log In/i });

    fireEvent.change(password, { target: { value: 'short' } });
    fireEvent.change(confirm, { target: { value: 'short' } });
    expect(submit).toBeDisabled();
    fireEvent.submit(submit.closest('form')!);
    expect(screen.getByText('Password must be at least 8 characters long.')).toBeInTheDocument();

    fireEvent.change(password, { target: { value: 'correct-horse-1' } });
    fireEvent.change(confirm, { target: { value: 'correct-horse-2' } });
    fireEvent.submit(submit.closest('form')!);
    expect(screen.getByText('Passwords do not match.')).toBeInTheDocument();

    fireEvent.change(confirm, { target: { value: 'correct-horse-1' } });
    fireEvent.click(submit);

    expect(await screen.findByText('Console')).toBeInTheDocument();
    const setupCall = fetchMock.mock.calls.find(([url]) => url === '/api/auth/setup')!;
    expect(JSON.parse(String(setupCall[1]!.body))).toEqual({ password: 'correct-horse-1' });
    expect(new Headers(setupCall[1]!.headers).get('X-Requested-With')).toBe('XMLHttpRequest');
  });

  it('shows the server message when setup fails and stays on the setup screen', async () => {
    stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: false, setup_required: true } },
      'POST /api/auth/setup': { status: 409, body: { detail: 'Admin is already set up.' } },
    });
    renderApp();

    fireEvent.change(await screen.findByPlaceholderText('Enter new master password...'), { target: { value: 'correct-horse-1' } });
    fireEvent.change(screen.getByPlaceholderText('Confirm master password...'), { target: { value: 'correct-horse-1' } });
    fireEvent.click(screen.getByRole('button', { name: /Set Up Admin & Log In/i }));

    expect(await screen.findByText('Admin is already set up.')).toBeInTheDocument();
    expect(screen.getByText('FIRST-RUN ADMIN SETUP')).toBeInTheDocument();
  });

  it('a 401 from any other API call returns the user to sign-in with its message', async () => {
    stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: true, setup_required: false } },
      'GET /api/logs': { status: 401, body: { detail: 'Session expired. Please sign in again.' } },
    });
    renderApp();

    fireEvent.click(await screen.findByRole('button', { name: 'Load logs' }));

    expect(await screen.findByRole('button', { name: /Sign In to Console/i })).toBeInTheDocument();
    expect(screen.getByText('Session expired. Please sign in again.')).toBeInTheDocument();
    expect(screen.queryByText('Console')).toBeNull();
  });

  it('a wrong password at sign-in shows the error without the session-expired event', async () => {
    const onUnauthorized = vi.fn();
    window.addEventListener('logshed:unauthorized', onUnauthorized);
    stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: false, setup_required: false } },
      'POST /api/auth/login': [
        { status: 401, body: { detail: 'Invalid password.' } },
        { status: 200, body: { status: 'ok' } },
      ],
    });
    renderApp();

    const input = await screen.findByPlaceholderText('Enter password...');
    fireEvent.change(input, { target: { value: 'wrong-password' } });
    fireEvent.click(screen.getByRole('button', { name: /Sign In to Console/i }));
    expect(await screen.findByText('Invalid password.')).toBeInTheDocument();
    expect(onUnauthorized).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: 'right-password' } });
    fireEvent.click(screen.getByRole('button', { name: /Sign In to Console/i }));
    expect(await screen.findByText('Console')).toBeInTheDocument();
    window.removeEventListener('logshed:unauthorized', onUnauthorized);
  });

  it('sign-out calls the logout endpoint, clears the session state and reloads', async () => {
    const fetchMock = stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: true, setup_required: false } },
      'POST /api/auth/logout': { status: 200, body: { status: 'ok' } },
    });
    renderApp();

    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));

    expect(await screen.findByRole('button', { name: /Sign In to Console/i })).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url, init]) => url === '/api/auth/logout' && init?.method === 'POST')).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('after sign-out the login page does not send the browser straight back to the identity provider', async () => {
    const navigate = vi.spyOn(navigateModule, 'navigateTo').mockImplementation(() => undefined);
    const oidc = { enabled: true, provider_name: 'Authelia', auto_redirect: true };
    stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: true, setup_required: false, password_login_enabled: true, oidc } },
      'POST /api/auth/logout': { status: 200, body: { status: 'ok' } },
    });
    try {
      renderApp();
      fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));
      expect(await screen.findByRole('button', { name: 'Sign in with Authelia' })).toBeEnabled();
      expect(navigate).not.toHaveBeenCalled();
      // Kept for the page Sign out reloads into, until the next sign-in
      expect(sessionStorage.getItem('logshed.signedOut')).toBe('1');
    } finally {
      navigate.mockRestore();
    }
  });

  it('sign-out still clears the state and reloads when the logout request fails', async () => {
    stubFetch({
      'GET /api/auth/status': { status: 200, body: { authenticated: true, setup_required: false } },
      'POST /api/auth/logout': { status: 500, text: 'boom' },
    });
    renderApp();

    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole('button', { name: /Sign In to Console/i })).toBeInTheDocument();
  });

  it('a failed status check shows its error on the sign-in screen', async () => {
    const fetchMock = stubFetch({ 'GET /api/auth/status': { status: 503, body: { detail: 'Database is starting up.' } } });
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    renderApp();

    expect(await screen.findByText('Database is starting up.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Sign In to Console/i })).toBeInTheDocument();
    // An HTTP answer is final: no retry
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  describe('status check with no answer (a phone waking from sleep)', () => {
    /** fetch rejects as a browser does with no answer, `failures` times, then says signed in. */
    function stubNetworkFailures(failures: number) {
      let calls = 0;
      const fetchMock = vi.fn(async () => {
        calls++;
        if (calls <= failures) throw new TypeError('Load failed');
        // A plain answer object: a real Response body needs event loop turns that fake timers do not run
        return { ok: true, status: 200, json: async () => ({ authenticated: true, setup_required: false }) } as Response;
      });
      vi.stubGlobal('fetch', fetchMock);
      return fetchMock;
    }

    /** Run fake time forward and let React render what it set. */
    async function advance(ms: number) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    }

    beforeEach(() => {
      vi.spyOn(console, 'warn').mockImplementation(() => undefined);
      vi.spyOn(console, 'error').mockImplementation(() => undefined);
    });

    it('asks again after a second and opens the console, never showing the sign-in form', async () => {
      vi.useFakeTimers();
      try {
        const fetchMock = stubNetworkFailures(1);
        renderApp();
        await advance(0);
        expect(screen.getByText('Loading')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Sign In to Console/i })).not.toBeInTheDocument();

        await advance(AUTH_RETRY_DELAYS_MS[0]);
        expect(screen.getByText('Console')).toBeInTheDocument();
        expect(fetchMock).toHaveBeenCalledTimes(2);
      } finally {
        vi.useRealTimers();
      }
    });

    it('asks again at once when the page becomes visible', async () => {
      vi.useFakeTimers();
      try {
        const fetchMock = stubNetworkFailures(1);
        renderApp();
        await advance(0);
        expect(fetchMock).toHaveBeenCalledTimes(1);

        document.dispatchEvent(new Event('visibilitychange'));
        await advance(0);
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(screen.getByText('Console')).toBeInTheDocument();
      } finally {
        vi.useRealTimers();
      }
    });

    it('asks at once on coming back online without using up the retry time', async () => {
      vi.useFakeTimers();
      try {
        const fetchMock = stubNetworkFailures(5);
        renderApp();
        await advance(0);
        // A flapping network: four online events in a row, each asking again at once, so five
        // attempts have failed within a second, as many as the scheduled retries make in 15 s
        for (let i = 0; i < 4; i++) {
          window.dispatchEvent(new Event('online'));
          await advance(0);
        }
        expect(fetchMock).toHaveBeenCalledTimes(5);
        expect(screen.getByText('Loading')).toBeInTheDocument();

        // The retry time is not used up: the next scheduled attempt answers
        await advance(AUTH_RETRY_DELAYS_MS[3]);
        expect(fetchMock).toHaveBeenCalledTimes(6);
        expect(screen.getByText('Console')).toBeInTheDocument();
      } finally {
        vi.useRealTimers();
      }
    });

    it('stops retrying once the page is gone', async () => {
      vi.useFakeTimers();
      try {
        const fetchMock = stubNetworkFailures(Infinity);
        const { unmount } = renderApp();
        await advance(0);
        unmount();
        await advance(20_000);
        expect(fetchMock).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('shows the sign-in form with the error once every retry has failed', async () => {
      vi.useFakeTimers();
      try {
        const fetchMock = stubNetworkFailures(Infinity);
        renderApp();
        const total = AUTH_RETRY_DELAYS_MS.reduce((a, b) => a + b, 0);
        await advance(total - 1);
        expect(screen.getByText('Loading')).toBeInTheDocument();

        await advance(1);
        expect(screen.getByText('Load failed')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Sign In to Console/i })).toBeInTheDocument();
        expect(fetchMock).toHaveBeenCalledTimes(AUTH_RETRY_DELAYS_MS.length + 1);
      } finally {
        vi.useRealTimers();
      }
    });
  });
});

describe('API client errors', () => {
  it('joins a FastAPI validation error list into one message', async () => {
    const err = await toApiError(
      json(422, { detail: [{ msg: 'field required' }, 'too long', { message: 'bad value' }] }),
      '/api/settings'
    );
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(422);
    expect(err.message).toBe('field required; too long; bad value');
  });

  it('uses a plain text body, and a default message for an empty one', async () => {
    expect((await toApiError(new Response('upstream timeout', { status: 502 }), '/api/x')).message).toBe('upstream timeout');
    expect((await toApiError(new Response('', { status: 500 }), '/api/x')).message).toBe('Request failed with status 500');
    expect((await toApiError(json(400, { detail: { code: 7 } }), '/api/x')).message).toBe('{"code":7}');
  });

  it('dispatches the session-expired event for a 401 except from login and setup', async () => {
    const onUnauthorized = vi.fn();
    window.addEventListener('logshed:unauthorized', onUnauthorized);

    await toApiError(json(401, { detail: 'Wrong password' }), '/api/auth/login');
    await toApiError(json(401, { detail: 'Already set up' }), '/api/auth/setup');
    expect(onUnauthorized).not.toHaveBeenCalled();

    await toApiError(json(401, { detail: 'Session expired' }), '/api/alerts/rules');
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    expect((onUnauthorized.mock.calls[0][0] as CustomEvent).detail).toEqual({ message: 'Session expired' });
    window.removeEventListener('logshed:unauthorized', onUnauthorized);
  });

  it('apiFetchBlob returns the body as a blob and throws an ApiError on failure', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) =>
      String(input) === '/api/export/logs'
        ? new Response('a,b\n1,2\n', { status: 200 })
        : json(404, { detail: 'Not found' })
    );
    vi.stubGlobal('fetch', fetchMock);

    const blob = await apiFetchBlob('/api/export/logs');
    // Node.js 20 returns its own Blob; Node.js 24 returns jsdom's, which has no text() but works with FileReader.
    const text = typeof blob.text === 'function'
      ? await blob.text()
      : await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result as string);
        reader.onerror = () => reject(reader.error);
        reader.readAsText(blob);
      });
    expect(text).toBe('a,b\n1,2\n');
    expect(new Headers(fetchMock.mock.calls[0][1]!.headers).get('X-Requested-With')).toBe('XMLHttpRequest');
    expect(fetchMock.mock.calls[0][1]!.credentials).toBe('include');

    await expect(apiFetchBlob('/api/export/missing')).rejects.toMatchObject({ status: 404, message: 'Not found' });
  });
});

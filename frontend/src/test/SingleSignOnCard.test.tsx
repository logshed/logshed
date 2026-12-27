import { screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderWithQuery } from './queryClient.tsx';
import { SingleSignOnCard } from '../components/settings/SingleSignOnCard.tsx';
import * as settingsApi from '../api/settings.ts';
import { makeOidcSettings, makeSettingsUpdateResponse, makeSystemSettings } from './apiFixtures.ts';

vi.mock('../api/settings.ts', () => ({
  MASKED_SECRET: '********',
  updateSettings: vi.fn(),
  fetchSettings: vi.fn(),
  testOidcProvider: vi.fn(),
}));

const ISSUER = 'https://auth.example.com';

const settingsWith = (oidc: Parameters<typeof makeOidcSettings>[0], envOverrides: Record<string, string> = {}) =>
  makeSystemSettings({ oidc: makeOidcSettings(oidc), env_overrides: envOverrides });

const saved = () => vi.mocked(settingsApi.updateSettings).mock.calls.at(-1)?.[0];

const statusRowText = (label: string) => {
  const dt = screen.getByText(label);
  return dt.parentElement?.textContent ?? '';
};
const badge = (label: string) => screen.getByText(label).nextElementSibling!.firstElementChild!;
const PENDING_NOTE = 'Stays enabled until an SSO sign-in succeeds with these settings';

describe('SingleSignOnCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(settingsApi.updateSettings).mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
  });

  it('shows the stored values, the masked secret, the redirect URI and a status badge per item', () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({
          oidc_enabled: true,
          issuer_url: ISSUER,
          client_id: 'logshed',
          client_secret: '********',
          enabled: true,
          redirect_uri: 'https://logs.example.com/api/auth/oidc/callback',
        })}
        onSettingsSaved={vi.fn()}
      />,
    );
    expect(screen.getByLabelText('Enable Single Sign-On')).toBeChecked();
    expect(screen.getByLabelText('Issuer URL')).toHaveValue(ISSUER);
    expect(screen.getByLabelText('Client ID')).toHaveValue('logshed');
    expect(screen.getByLabelText('Client Secret (Masked)')).toHaveValue('********');
    expect(screen.getByText('https://logs.example.com/api/auth/oidc/callback')).toBeInTheDocument();
    expect(statusRowText('Single Sign-On')).toBe('Single Sign-OnEnabled');
    expect(statusRowText('Password Sign-In')).toBe('Password Sign-InEnabled');
    expect(statusRowText('Auto-Redirect')).toBe('Auto-RedirectDisabled');
  });

  it('places Allowed Groups ahead of Scopes and shows contextual Client Secret help', () => {
    const { rerender } = renderWithQuery(
      <SingleSignOnCard settings={settingsWith({})} onSettingsSaved={vi.fn()} />,
    );
    const groups = screen.getByLabelText('Allowed Groups');
    const scopes = screen.getByLabelText('Scopes');
    expect(groups.compareDocumentPosition(scopes) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    const secretHelpBtn = screen.getByRole('button', { name: 'About Client Secret (Masked)' });
    expect(secretHelpBtn).toHaveAccessibleDescription('Leave blank for a public client (PKCE).');

    rerender(
      <SingleSignOnCard settings={settingsWith({ client_secret: '********' })} onSettingsSaved={vi.fn()} />,
    );
    expect(screen.getByRole('button', { name: 'About Client Secret (Masked)' })).toHaveAccessibleDescription(
      'Leave masked to keep the saved secret, or clear to remove it.',
    );
  });

  it('says that a changed issuer clears the saved secret, before and after the save', async () => {
    vi.mocked(settingsApi.updateSettings).mockResolvedValue(
      makeSettingsUpdateResponse({ oidc_client_secret_cleared: true }),
    );
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({ oidc_enabled: true, issuer_url: ISSUER, client_secret: '********' })}
        onSettingsSaved={vi.fn()}
      />,
    );
    const issuer = screen.getByLabelText('Issuer URL');
    const warning = /Saving clears the saved secret/;
    fireEvent.change(issuer, { target: { value: `${ISSUER}/` } });
    expect(screen.queryByText(warning)).not.toBeInTheDocument();
    fireEvent.change(issuer, { target: { value: 'https://other.example.com' } });
    expect(screen.getByText(warning)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Client Secret (Masked)'), { target: { value: 'new-secret' } });
    expect(screen.queryByText(warning)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Client Secret (Masked)'), { target: { value: '********' } });

    fireEvent.click(screen.getByRole('button', { name: 'Save Single Sign-On' }));
    expect(await screen.findByText(/Client secret cleared because the issuer URL changed/)).toBeInTheDocument();
    expect(saved()).toEqual({ oidc_issuer_url: 'https://other.example.com' });
  });

  it('warns that a secret from the environment goes to a changed issuer', async () => {
    // An older secret saved beneath the variable is cleared, which changes nothing the user sees
    vi.mocked(settingsApi.updateSettings).mockResolvedValue(
      makeSettingsUpdateResponse({ oidc_client_secret_cleared: true }),
    );
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith(
          { oidc_enabled: true, issuer_url: ISSUER },
          { oidc_client_secret: 'OIDC_CLIENT_SECRET' },
        )}
        onSettingsSaved={vi.fn()}
      />,
    );
    const warning = /Signing in will send the secret from OIDC_CLIENT_SECRET to this address/;
    expect(screen.queryByText(warning)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Issuer URL'), { target: { value: 'https://other.example.com' } });
    expect(screen.getByText(warning)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Save Single Sign-On' }));
    expect(await screen.findByText('Saved')).toBeInTheDocument();
    expect(screen.queryByText(/Client secret cleared/)).not.toBeInTheDocument();
  });

  it('asks for the Public Instance URL in Settings > Application when there is no redirect URI', () => {
    const { rerender } = renderWithQuery(<SingleSignOnCard settings={settingsWith({})} onSettingsSaved={vi.fn()} />);
    expect(screen.getByText(/Set the Public Instance URL in Settings > Application first/)).toBeInTheDocument();

    rerender(
      <SingleSignOnCard
        settings={makeSystemSettings({ app_url: 'https://logs.example.com/logshed', oidc: makeOidcSettings({ redirect_uri: '' }) })}
        onSettingsSaved={vi.fn()}
      />,
    );
    expect(screen.getByText(/Update the Public Instance URL in Settings > Application to a root/)).toBeInTheDocument();
  });

  it('clears dirty state and shows the masked value after saving a new client secret', async () => {
    const onDirty = vi.fn();
    let current = settingsWith({ oidc_enabled: true, enabled: true, issuer_url: ISSUER, client_id: 'logshed' });
    const { rerender } = renderWithQuery(
      <SingleSignOnCard
        settings={current}
        onSettingsSaved={async () => {
          current = settingsWith({
            oidc_enabled: true,
            enabled: true,
            issuer_url: ISSUER,
            client_id: 'logshed',
            client_secret: '********',
          });
          rerender(
            <SingleSignOnCard settings={current} onSettingsSaved={vi.fn()} onDirtyChange={onDirty} />,
          );
        }}
        onDirtyChange={onDirty}
      />,
    );

    const secretInput = screen.getByLabelText('Client Secret (Masked)');
    fireEvent.change(secretInput, { target: { value: 'brand-new-' + 'secret' } });
    await waitFor(() => expect(onDirty).toHaveBeenLastCalledWith(true));

    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => {
      expect(onDirty).toHaveBeenLastCalledWith(false);
      expect(screen.getByLabelText('Client Secret (Masked)')).toHaveValue('********');
      expect(screen.queryByRole('button', { name: /^Save/ })).not.toBeInTheDocument();
    });
  });

  it('saves only the changed fields, keeping the stored secret and an untouched switch', async () => {
    const onSaved = vi.fn();
    const onDirty = vi.fn();
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({
          oidc_enabled: true,
          enabled: true,
          issuer_url: ISSUER,
          client_id: 'logshed',
          client_secret: '********',
        })}
        onSettingsSaved={onSaved}
        onDirtyChange={onDirty}
      />,
    );
    fireEvent.change(screen.getByLabelText('Allowed Groups'), { target: { value: ' admins ' } });
    await waitFor(() => expect(onDirty).toHaveBeenLastCalledWith(true));
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saved()).toEqual({ oidc_allowed_groups: 'admins' });
  });

  it('toggles Enable Single Sign-On off without clearing saved provider fields', async () => {
    const onSaved = vi.fn();
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({
          oidc_enabled: null,
          enabled: true,
          issuer_url: ISSUER,
          client_id: 'logshed',
          client_secret: '********',
        })}
        onSettingsSaved={onSaved}
      />,
    );
    const toggle = screen.getByLabelText('Enable Single Sign-On');
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saved()).toEqual({ oidc_enabled: false });
  });

  it('keeps SSO disabled when saving provider details before enabling the toggle on a fresh install', async () => {
    const onSaved = vi.fn();
    renderWithQuery(<SingleSignOnCard settings={settingsWith({})} onSettingsSaved={onSaved} />);
    expect(screen.getByLabelText('Enable Single Sign-On')).not.toBeChecked();
    fireEvent.change(screen.getByLabelText('Issuer URL'), { target: { value: ISSUER } });
    fireEvent.change(screen.getByLabelText('Client ID'), { target: { value: 'logshed' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(saved()).toEqual({ oidc_issuer_url: ISSUER, oidc_client_id: 'logshed', oidc_enabled: false });
  });

  it('sends a switch the user turned on', async () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({ oidc_enabled: true, enabled: true, issuer_url: ISSUER, client_id: 'logshed' })}
        onSettingsSaved={vi.fn()}
      />,
    );
    fireEvent.click(screen.getByLabelText('Disable password sign-in'));
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => expect(saved()).toEqual({ oidc_disable_password_login: true }));
  });

  it('shows the values the environment sets, locked, and leaves the other fields editable', async () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith(
          { oidc_enabled: true, issuer_url: 'https://env.example.com', client_id: 'stored-client', auto_redirect: true },
          { oidc_issuer_url: 'OIDC_ISSUER_URL', oidc_auto_redirect: 'OIDC_AUTO_REDIRECT', oidc_client_secret: 'OIDC_CLIENT_SECRET' },
        )}
        onSettingsSaved={vi.fn()}
      />,
    );
    const issuer = screen.getByLabelText('Issuer URL');
    expect(issuer).toHaveValue('https://env.example.com');
    expect(issuer).toBeDisabled();
    expect(issuer).toHaveAccessibleDescription('Locked by OIDC_ISSUER_URL');
    const secret = screen.getByLabelText('Client Secret (Masked)');
    expect(secret).toHaveValue('');
    expect(secret).toBeDisabled();
    expect(secret).toHaveAttribute('placeholder', 'Set by OIDC_CLIENT_SECRET');
    const redirect = screen.getByLabelText('Auto-redirect to provider');
    expect(redirect).toBeChecked();
    expect(redirect).toBeDisabled();
    expect(screen.getByText('OIDC_AUTO_REDIRECT')).toHaveClass('font-mono');
    expect(screen.queryByText(/OIDC_\* variables are set on the container/)).toBeNull();

    // Locked fields cannot make the card dirty; an editable one is sent alone
    const clientId = screen.getByLabelText('Client ID');
    expect(clientId).toBeEnabled();
    expect(screen.queryByRole('button', { name: /^Save/ })).toBeNull();
    fireEvent.change(clientId, { target: { value: 'edited' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await waitFor(() => expect(saved()).toEqual({ oidc_client_id: 'edited' }));
  });

  it('locks a switch the environment sets either way, showing its value', () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith(
          { disable_password_login: false },
          { oidc_disable_password_login: 'OIDC_DISABLE_PASSWORD_LOGIN' },
        )}
        onSettingsSaved={vi.fn()}
      />,
    );
    const box = screen.getByLabelText('Disable password sign-in');
    expect(box).toBeDisabled();
    expect(box).not.toBeChecked();
    expect(screen.getByTestId('env-lock')).toHaveTextContent('Locked by OIDC_DISABLE_PASSWORD_LOGIN');
    expect(screen.getByLabelText('Auto-redirect to provider')).toBeEnabled();
  });

  it('shows Pending password status when waiting for a successful SSO sign-in', () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({
          oidc_enabled: true,
          issuer_url: ISSUER,
          enabled: true,
          disable_password_login: true,
          password_login: 'pending',
          auto_redirect_active: true,
        })}
        onSettingsSaved={vi.fn()}
      />,
    );
    expect(statusRowText('Single Sign-On')).toBe('Single Sign-OnEnabled');
    expect(statusRowText('Password Sign-In')).toBe('Password Sign-InPending');
    expect(badge('Password Sign-In')).toHaveClass('text-warning-300');
    expect(badge('Auto-Redirect')).toHaveClass('text-success-400');
    expect(screen.getByText(PENDING_NOTE)).toBeInTheDocument();
    expect(statusRowText('Auto-Redirect')).toBe('Auto-RedirectEnabled');
  });

  it('shows a warning badge and the reason under it when single sign-on has a configuration problem', () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({ issuer_url: ISSUER, problem: 'it needs both the issuer URL and the client ID.' })}
        onSettingsSaved={vi.fn()}
      />,
    );
    expect(statusRowText('Single Sign-On')).toBe('Single Sign-OnDisabled');
    expect(badge('Single Sign-On')).toHaveClass('text-warning-300');
    expect(screen.getByText('It needs both the issuer URL and the client ID.')).toHaveClass('text-warning-300');
    expect(statusRowText('Password Sign-In')).toBe('Password Sign-InEnabled');
    expect(statusRowText('Auto-Redirect')).toBe('Auto-RedirectDisabled');
  });

  it('shows idle disabled status when explicitly disabled', () => {
    renderWithQuery(
      <SingleSignOnCard
        settings={settingsWith({ oidc_enabled: false, issuer_url: ISSUER, client_id: 'logshed', enabled: false })}
        onSettingsSaved={vi.fn()}
      />,
    );
    expect(screen.getByLabelText('Enable Single Sign-On')).not.toBeChecked();
    expect(badge('Single Sign-On')).toHaveClass('text-fg-soft');
    expect(screen.queryByText(PENDING_NOTE)).toBeNull();
    expect(statusRowText('Single Sign-On')).toBe('Single Sign-OnDisabled');
    expect(statusRowText('Password Sign-In')).toBe('Password Sign-InEnabled');
    expect(statusRowText('Auto-Redirect')).toBe('Auto-RedirectDisabled');
  });

  it('tests the unsaved values even while Single Sign-On is toggled off', async () => {
    vi.mocked(settingsApi.testOidcProvider).mockResolvedValue({ ok: true, message: 'Found the provider.' });
    renderWithQuery(
      <SingleSignOnCard settings={settingsWith({ oidc_enabled: false, client_secret: '********' })} onSettingsSaved={vi.fn()} />,
    );
    expect(screen.getByLabelText('Enable Single Sign-On')).not.toBeChecked();
    const test = screen.getByRole('button', { name: 'Test' });
    expect(test).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Issuer URL'), { target: { value: `${ISSUER} ` } });
    fireEvent.change(screen.getByLabelText('Client ID'), { target: { value: 'logshed' } });
    fireEvent.click(test);
    expect(await screen.findByText('Found the provider.')).toBeInTheDocument();
    expect(settingsApi.testOidcProvider).toHaveBeenCalledWith({ issuer_url: ISSUER, client_id: 'logshed', client_secret: null });
    expect(settingsApi.updateSettings).not.toHaveBeenCalled();
  });

  it('shows a failed test', async () => {
    vi.mocked(settingsApi.testOidcProvider).mockResolvedValue({ ok: false, message: 'HTTP 500 from the provider.' });
    renderWithQuery(<SingleSignOnCard settings={settingsWith({ issuer_url: ISSUER })} onSettingsSaved={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Test' }));
    expect(await screen.findByText('HTTP 500 from the provider.')).toBeInTheDocument();
  });
});

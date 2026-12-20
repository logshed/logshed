import React from 'react';
import { screen, fireEvent, waitFor, act } from '@testing-library/react';
import { startTheme } from '../utils/theme.ts';
import { renderWithQuery } from './queryClient.tsx';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { SettingsPanel, pathToSettingsSubTab, settingsSubTabToPath } from '../components/settings/SettingsPanel.tsx';
import * as settingsApi from '../api/settings.ts';
import * as aiApi from '../api/ai.ts';
import * as authApi from '../api/auth.ts';
import * as systemApi from '../api/system.ts';
import * as notifApi from '../api/notifications.ts';
import * as tokensApi from '../api/tokens.ts';
import * as dockerHostsApi from '../api/dockerHosts.ts';
import { DEFAULT_SYSTEM_PROMPT } from '../utils/aiPrompt.ts';
import { chooseOption, optionLabels, shownValue } from './selectDropdownHelpers.ts';
import { makeAiModelInfo, makeAiModelsResponse, makeOidcSettings, makeSettingsUpdateResponse, makeSystemSettings, makeVersionInfo } from './apiFixtures.ts';
import { helpText } from './tooltipQueries.ts';

const mockLogout = vi.fn();
vi.mock('../context/AuthContext.tsx', () => ({
  useAuth: () => ({
    logout: mockLogout,
    isAuthenticated: true,
    setupRequired: false,
    isLoading: false,
  }),
}));

describe('SettingsPanel Component', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.history.pushState(null, '', '/settings');
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
      current_version: '1.1.0-beta.3',
      latest_version: '1.0.0',
      update_available: false,
      checked_at: 1700000000.0,
    }));
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
    }));

    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'gemini',
      models: [
        makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' }),
        makeAiModelInfo({ id: 'gemini-2.5-flash', name: 'Gemini 2.5 Flash' }),
        makeAiModelInfo({ id: 'gemini-2.5-pro', name: 'Gemini 2.5 Pro' }),
        makeAiModelInfo({ id: 'gemini-2.0-flash', name: 'Gemini 2.0 Flash' }),
        makeAiModelInfo({ id: 'gemini-1.5-flash', name: 'Gemini 1.5 Flash' }),
      ],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
    vi.spyOn(notifApi, 'fetchNotificationChannels').mockResolvedValue([]);
    vi.spyOn(tokensApi, 'fetchApiTokens').mockResolvedValue([]);
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
  });

  it('renders AI System Instructions card, allows editing and saving ai_system_prompt', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText(/AI System Instructions/i)).toBeInTheDocument();
    });
    expect(helpText('AI System Instructions')).toMatch(
      /The three diagnosis cards come from the ## Summary, ## Root Cause and ## Actionable Remediation headings/
    );

    const sysTextarea = screen.getByPlaceholderText('Enter system instructions...');
    expect((sysTextarea as HTMLTextAreaElement).value).toContain('expert systems engineer');

    // Edit system prompt
    fireEvent.change(sysTextarea, {
      target: { value: 'Custom instructions for homelab root-cause diagnosis.' },
    });

    const saveBtn = screen.getByRole('button', { name: 'Save AI Provider' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          ai_system_prompt: 'Custom instructions for homelab root-cause diagnosis.',
        })
      );
    });
  });

  it('only displays Reset to Default button when AI System Instructions are modified from default', async () => {
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText(/AI System Instructions/i)).toBeInTheDocument();
    });
    expect(helpText('AI System Instructions')).toMatch(
      /The three diagnosis cards come from the ## Summary, ## Root Cause and ## Actionable Remediation headings/
    );

    const sysTextarea = screen.getByPlaceholderText('Enter system instructions...');

    // On initial load with default prompt, Reset to Default button should NOT be visible
    expect(screen.queryByRole('button', { name: /Reset to Default/i })).toBeNull();

    // Alter system instructions
    fireEvent.change(sysTextarea, {
      target: { value: 'Temporary altered instructions' },
    });
    expect((sysTextarea as HTMLTextAreaElement).value).toBe('Temporary altered instructions');

    // Reset button should now appear
    const resetBtn = screen.getByRole('button', { name: /Reset to Default/i });
    expect(resetBtn).toBeInTheDocument();

    // Clicking Reset button resets instructions and hides the button
    fireEvent.click(resetBtn);
    expect((sysTextarea as HTMLTextAreaElement).value).toContain('expert systems engineer');
    expect(screen.queryByRole('button', { name: /Reset to Default/i })).toBeNull();

    // Modifying again shows button, then typing back default hides it without clicking
    fireEvent.change(sysTextarea, {
      target: { value: 'Another custom instruction' },
    });
    expect(screen.getByRole('button', { name: /Reset to Default/i })).toBeInTheDocument();

    fireEvent.change(sysTextarea, {
      target: { value: DEFAULT_SYSTEM_PROMPT },
    });
    expect(screen.queryByRole('button', { name: /Reset to Default/i })).toBeNull();
  });

  it('locks the instance URL and log level the environment sets', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      app_url: 'https://env.example.com',
      internal_log_level: 'ERROR',
      env_overrides: { app_url: 'APP_URL', internal_log_level: 'LOGSHED_INTERNAL_LOG_LEVEL' },
    }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText('Internal Application Logging')).toBeInTheDocument();
    });
    const url = screen.getByLabelText('Public Instance URL');
    expect(url).toHaveValue('https://env.example.com');
    expect(url).toBeDisabled();
    expect(url).toHaveAccessibleDescription('Locked by APP_URL');
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    expect(shownValue(select)).toMatch(/^ERROR /);
    expect(select).toBeDisabled();
    expect(select).toHaveAccessibleDescription('Locked by LOGSHED_INTERNAL_LOG_LEVEL');
  });

  it('displays Reset to Default immediately on load when settings contain a custom system prompt', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      ai_system_prompt: 'Pre-existing custom system prompt from database',
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
    }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText(/AI System Instructions/i)).toBeInTheDocument();
    });
    expect(helpText('AI System Instructions')).toMatch(
      /The three diagnosis cards come from the ## Summary, ## Root Cause and ## Actionable Remediation headings/
    );

    // Custom prompt loaded -> Reset to Default button should be visible immediately
    const resetBtn = screen.getByRole('button', { name: /Reset to Default/i });
    expect(resetBtn).toBeInTheDocument();

    // Clicking it resets to DEFAULT_SYSTEM_PROMPT and hides the button
    fireEvent.click(resetBtn);
    const sysTextarea = screen.getByPlaceholderText('Enter system instructions...');
    expect((sysTextarea as HTMLTextAreaElement).value).toBe(DEFAULT_SYSTEM_PROMPT);
    expect(screen.queryByRole('button', { name: /Reset to Default/i })).toBeNull();
  });

  it('does not display Reset to Default when text matches default with Windows CRLF line endings', async () => {
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText(/AI System Instructions/i)).toBeInTheDocument();
    });
    expect(helpText('AI System Instructions')).toMatch(
      /The three diagnosis cards come from the ## Summary, ## Root Cause and ## Actionable Remediation headings/
    );

    const sysTextarea = screen.getByPlaceholderText('Enter system instructions...');
    const crlfPrompt = DEFAULT_SYSTEM_PROMPT.replace(/\n/g, '\r\n');

    fireEvent.change(sysTextarea, {
      target: { value: crlfPrompt },
    });

    // Despite CRLF differences, semantic instructions match default so Reset button must NOT appear
    expect(screen.queryByRole('button', { name: /Reset to Default/i })).toBeNull();
  });

  it('keeps Save button hidden on initial load with masked API key, activates on edit, and shows inline feedback on save', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
    }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText(/On-Demand AI Provider Configuration/i)).toBeInTheDocument();
    });

    // Initial state: not dirty, so the card shows no Save
    expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();

    // Edit Default Model Name via dropdown
    chooseOption(screen.getByLabelText('AI Model'), 'gemini-2.5-flash');

    // Active state: dirty, Save is shown at the card's foot
    const saveBtn = screen.getByRole('button', { name: 'Save AI Provider' });
    expect(saveBtn).toBeInTheDocument();
    expect(saveBtn).not.toBeDisabled();

    // Click Save
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          ai_model: 'gemini-2.5-flash',
        })
      );
      // Real-time inline feedback displayed adjacent to button
      expect(screen.getByText('Saved')).toBeInTheDocument();
    });
  });

  it('renders model discovery dropdown and allows selecting discovered models', async () => {
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText(/On-Demand AI Provider Configuration/i)).toBeInTheDocument();
      // Gemini provider default model is selected in dropdown
      expect(shownValue(screen.getByLabelText('AI Model'))).toMatch(/gemini-3.7-flash/i);
    });

    // Discovered models include reasoning badges
    const models = optionLabels(screen.getByLabelText('AI Model'));
    expect(models).toContain('gemini-3.7-flash');
    expect(models).toContain('gemini-2.5-flash');

    // Switch to OpenAI
    const providerSelect = screen.getByLabelText('AI Provider');
    chooseOption(providerSelect, 'OpenAI');

    await waitFor(() => {
      expect(aiApi.getAiModels).toHaveBeenCalledWith('openai', false);
    });
  });

  it('gives the model picker a search box for every provider, short list or long', async () => {
    renderWithQuery(<SettingsPanel />);
    await waitFor(() => expect(shownValue(screen.getByLabelText('AI Model'))).toMatch(/gemini-3.7-flash/i));

    fireEvent.click(screen.getByLabelText('AI Model'));
    fireEvent.change(screen.getByRole('combobox', { name: 'Search AI Model' }), { target: { value: '2.5' } });
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual([
      'gemini-2.5-flash',
      'gemini-2.5-pro',
      'Custom model name...',
    ]);
  });

  it('loads with OpenRouter saved as the provider: its key and model, and no error', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'openrouter',
      ai_model: 'openai/gpt-6-luna',
      ai_api_key: '********',
      ai_base_url: null,
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
      ai_providers_config: {
        openrouter: {
          has_api_key: true,
          ai_api_key: '********',
          ai_model: 'openai/gpt-6-luna',
          ai_base_url: null,
        },
      },
    }));
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'openrouter',
      models: [
        makeAiModelInfo({ id: 'openai/gpt-6-luna', name: 'GPT-6 Luna' }),
        makeAiModelInfo({ id: 'google/gemini-3.7-flash', name: 'Gemini 3.7 Flash' }),
      ],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => expect(shownValue(screen.getByLabelText('AI Model'))).toBe('openai/gpt-6-luna'));
    expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenRouter');
    expect(optionLabels(screen.getByLabelText('AI Model'))).toContain('google/gemini-3.7-flash');
    expect(screen.queryByText(/Cannot read properties/)).toBeNull();
    expect(screen.queryByText(/API Key Required/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();
  });

  it('OpenRouter has no base URL field and marks a model it is retiring', async () => {
    vi.spyOn(aiApi, 'getAiModels').mockImplementation(async (provider) => (makeAiModelsResponse({
      provider: provider ?? 'gemini',
      models:
        provider === 'openrouter'
          ? [
              makeAiModelInfo({ id: 'google/gemini-3.7-flash', name: 'Google: Gemini 3.7 Flash' }),
              makeAiModelInfo({ id: 'z-ai/glm-5.1', name: 'Z.ai: GLM 5.1', is_deprecated: true }),
            ]
          : [makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' })],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    })));
    renderWithQuery(<SettingsPanel />);
    await waitFor(() => expect(shownValue(screen.getByLabelText('AI Model'))).toMatch(/gemini-3.7-flash/i));

    chooseOption(screen.getByLabelText('AI Provider'), 'OpenRouter');
    await waitFor(() => expect(aiApi.getAiModels).toHaveBeenCalledWith('openrouter', false));
    expect(screen.queryByLabelText(/^Custom Base URL/i)).toBeNull();
    await waitFor(() => expect(shownValue(screen.getByLabelText('AI Model'))).toBe('google/gemini-3.7-flash'));

    fireEvent.click(screen.getByLabelText('AI Model'));
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual([
      'google/gemini-3.7-flash',
      'z-ai/glm-5.1being retired',
      'Custom model name...',
    ]);
  });

  it('shows the AI notices and the encryption label in the interface font, not monospace', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_provider: 'openrouter',
      ai_model: 'google/gemini-3.7-flash',
      ai_api_key: '',
      ai_base_url: null,
      ai_enabled: true,
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: false,
    }));
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue({
      provider: 'openrouter', models: [], has_api_key: false, cached_at: null, is_live: false,
      error: 'No API key configured for OpenRouter.',
    });
    renderWithQuery(<SettingsPanel />);

    const notice = await screen.findByText(/API Key Required to Discover Models/);
    expect(notice.closest('.font-mono')).toBeNull();
    expect(screen.getByText('Keys encrypted at rest').closest('.font-mono')).toBeNull();
  });

  it('shows a model list error in the interface font, not monospace', async () => {
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue({
      provider: 'gemini', models: [], has_api_key: true, cached_at: null, is_live: false,
      error: 'The provider did not answer.',
    });
    renderWithQuery(<SettingsPanel />);

    const error = await screen.findByText('The provider did not answer.');
    expect(error.closest('.font-mono')).toBeNull();
  });

  it('renders "Keys encrypted at rest" badge, card title, and explanatory encryption help', async () => {
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText('On-Demand AI Provider Configuration')).toBeInTheDocument();
    });

    // Badge
    expect(screen.getByText('Keys encrypted at rest')).toBeInTheDocument();

    // How the keys are kept, behind the card's help
    expect(helpText('On-Demand AI Provider Configuration')).toBe(
      'API keys are encrypted in the database, so database exports, disk copies and backups do not expose them.',
    );
  });

  it('renders internal log severity dropdown, marks form dirty on change, and saves internal_log_level', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByText('Internal Application Logging')).toBeInTheDocument();
    });

    const select = screen.getByLabelText('Internal Log Severity Threshold');
    expect(shownValue(select)).toMatch(/^WARNING /);

    // Change to ERROR
    chooseOption(select, /^ERROR /);
    expect(shownValue(select)).toMatch(/^ERROR /);

    const saveBtn = screen.getByRole('button', { name: 'Save Internal Application Logging' });
    expect(saveBtn).not.toBeDisabled();

    fireEvent.click(saveBtn);

    await waitFor(() => {
      // Only the changed field is sent
      expect(updateSpy).toHaveBeenCalledWith({ internal_log_level: 'ERROR' });
    });
  });

  it('shows the card Save and Discard when dirty, and saves settings', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    // No unsaved changes initially
    expect(screen.queryByText('Unsaved changes')).toBeNull();

    // Modify a field (internal log level)
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^DEBUG /);

    // The card says it has unsaved changes
    await waitFor(() => {
      expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
    });

    // The card's foot has its Save
    const saveChangesBtn = screen.getByRole('button', { name: 'Save Internal Application Logging' });
    expect(saveChangesBtn).toBeInTheDocument();

    // Click Save
    fireEvent.click(saveChangesBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          internal_log_level: 'DEBUG',
        })
      );
    });
  });

  it('resets form values back to baseline and hides the card buttons when Discard is clicked', async () => {
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    const select = screen.getByLabelText('Internal Log Severity Threshold');
    expect(shownValue(select)).toMatch(/^WARNING /);

    // Change value
    chooseOption(select, /^CRITICAL /);
    expect(shownValue(select)).toMatch(/^CRITICAL /);

    // Discard appears at the card's foot
    const discardBtn = screen.getByRole('button', { name: 'Discard Internal Application Logging changes' });
    expect(discardBtn).toBeInTheDocument();

    // Click Discard
    fireEvent.click(discardBtn);

    // Value should revert to baseline WARNING and the buttons go
    expect(shownValue(select)).toMatch(/^WARNING /);
    await waitFor(() => {
      expect(screen.queryByText('Unsaved changes')).toBeNull();
    });
  });

  it('reports dirty state through onDirtyChange callback and triggers beforeunload guard', async () => {
    const onDirtyChange = vi.fn();
    renderWithQuery(<SettingsPanel onDirtyChange={onDirtyChange} />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    expect(onDirtyChange).toHaveBeenCalledWith(false);

    // Modify a field
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^INFO /);

    await waitFor(() => {
      expect(onDirtyChange).toHaveBeenCalledWith(true);
    });

    // Test beforeunload event
    const event = new Event('beforeunload', { cancelable: true }) as BeforeUnloadEvent;
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);

    // Discard changes
    const discardButton = screen.getByRole('button', { name: 'Discard Internal Application Logging changes' });
    fireEvent.click(discardButton);

    await waitFor(() => {
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
    });
  });

  it('validates password fields and shows error when passwords do not match', async () => {
    renderWithQuery(<SettingsPanel initialSubTab="security" />);

    await waitFor(() => {
      expect(screen.getByText('Change Admin Password')).toBeInTheDocument();
    });

    const currentPwdInput = screen.getByLabelText(/Current Password/i);
    const newPwdInput = screen.getByLabelText(/^New Password/i);
    const confirmPwdInput = screen.getByLabelText(/Confirm New Password/i);
    const submitBtn = screen.getByRole('button', { name: /Update Password/i });

    fireEvent.change(currentPwdInput, { target: { value: 'oldpassword123' } });
    fireEvent.change(newPwdInput, { target: { value: 'newpassword123' } });
    fireEvent.change(confirmPwdInput, { target: { value: 'mismatchpassword123' } });

    expect(submitBtn).toBeDisabled();

    const form = currentPwdInput.closest('form')!;
    fireEvent.submit(form);

    await waitFor(() => {
      expect(screen.getByText('New passwords do not match.')).toBeInTheDocument();
    });
  });

  it('handles successful admin password change with login notice and logout redirect', async () => {
    const changePwdSpy = vi.spyOn(authApi, 'changePassword').mockResolvedValue({ status: 'ok' });

    renderWithQuery(<SettingsPanel initialSubTab="security" />);

    await waitFor(() => {
      expect(screen.getByText('Change Admin Password')).toBeInTheDocument();
    });

    const currentPwdInput = screen.getByLabelText(/Current Password/i);
    const newPwdInput = screen.getByLabelText(/^New Password/i);
    const confirmPwdInput = screen.getByLabelText(/Confirm New Password/i);
    const submitBtn = screen.getByRole('button', { name: /Update Password/i });

    fireEvent.change(currentPwdInput, { target: { value: 'oldpassword123' } });
    fireEvent.change(newPwdInput, { target: { value: 'newpassword123' } });
    fireEvent.change(confirmPwdInput, { target: { value: 'newpassword123' } });

    expect(submitBtn).not.toBeDisabled();
    vi.useFakeTimers();
    try {
      await act(async () => {
        fireEvent.click(submitBtn);
      });
      expect(changePwdSpy).toHaveBeenCalledWith('oldpassword123', 'newpassword123');
      expect(sessionStorage.getItem('login_notice')).toBe(
        'Admin password changed successfully. Please sign in with your new password.'
      );
      expect(
        screen.getByText('Admin password changed successfully. Redirecting to sign in...')
      ).toBeInTheDocument();

      // The sign-out follows after a 1 second pause, so the message can be read
      await act(async () => {
        await vi.advanceTimersByTimeAsync(900);
      });
      expect(mockLogout).not.toHaveBeenCalled();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
      });
      expect(mockLogout).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders About LogShed section on application tab with installed version and up to date status', async () => {
    renderWithQuery(<SettingsPanel initialSubTab="app" />);

    await waitFor(() => {
      expect(screen.getByText('About LogShed')).toBeInTheDocument();
    });

    expect(screen.getByText('v1.1.0-beta.3')).toBeInTheDocument();
    expect(screen.getByText('LogShed is up to date')).toBeInTheDocument();
    expect(screen.getByText(/MIT License - Copyright \(c\) 2026 LogShed Contributors/)).toBeInTheDocument();

    const repoLink = screen.getByRole('link', { name: /GitHub Repository/i });
    expect(repoLink).toHaveAttribute('href', 'https://github.com/logshed/logshed');
    expect(repoLink).toHaveAttribute('target', '_blank');

    const changelogLink = screen.getByRole('link', { name: /Changelog/i });
    expect(changelogLink).toHaveAttribute('href', 'https://github.com/logshed/logshed/blob/main/CHANGELOG.md');
    expect(changelogLink).toHaveAttribute('target', '_blank');

    const sponsorLink = screen.getByRole('link', { name: /Sponsor LogShed/i });
    expect(sponsorLink).toHaveAttribute('href', 'https://github.com/sponsors/BenHornerTech');
    expect(sponsorLink).toHaveAttribute('target', '_blank');
    expect(sponsorLink).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('does not render About LogShed section on advanced tab', async () => {
    renderWithQuery(<SettingsPanel initialSubTab="advanced" />);

    await waitFor(() => {
      expect(screen.getByText('Advanced System Settings')).toBeInTheDocument();
    });

    expect(screen.queryByText('About LogShed')).not.toBeInTheDocument();
  });

  it('renders App update available notice in About section when newer GHCR version exists', async () => {
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
      current_version: '1.1.0-beta.3',
      latest_version: '1.2.0',
      update_available: true,
      check_enabled: true,
      checked_at: 1700000000.0,
    }));

    renderWithQuery(<SettingsPanel initialSubTab="app" />);

    await waitFor(() => {
      expect(screen.getByText('About LogShed')).toBeInTheDocument();
    });

    expect(screen.getByText(/App update available:/i)).toBeInTheDocument();
    expect(screen.getByText('v1.2.0')).toBeInTheDocument();

    const releaseNotesLink = screen.getByRole('link', { name: /Release Notes/i });
    expect(releaseNotesLink).toHaveAttribute('href', 'https://github.com/logshed/logshed/releases');
  });

  it('renders Container Repository Moved warning in About section when repo_deprecated is true', async () => {
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue({
      current_version: '1.2.0',
      latest_version: '1.2.0',
      update_available: false,
      check_enabled: true,
      checked_at: 1700000000.0,
      repo_deprecated: true,
    });

    renderWithQuery(<SettingsPanel initialSubTab="app" />);

    await waitFor(() => {
      expect(screen.getByText('Container Repository Moved')).toBeInTheDocument();
    });

    expect(screen.getByText(/ghcr\.io\/benhornertech\/logshed/i)).toBeInTheDocument();
    expect(screen.getByText(/ghcr\.io\/logshed\/logshed/i)).toBeInTheDocument();
  });

  it('renders Update checks are disabled in About section when check_enabled is false', async () => {
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
      current_version: '1.1.0-beta.3',
      latest_version: '1.2.0',
      update_available: true,
      check_enabled: false,
      checked_at: 1700000000.0,
    }));

    renderWithQuery(<SettingsPanel initialSubTab="app" />);

    await waitFor(() => {
      expect(screen.getByText('About LogShed')).toBeInTheDocument();
    });

    expect(screen.getByText('Update checks are disabled')).toBeInTheDocument();
    expect(screen.queryByText(/App update available:/i)).not.toBeInTheDocument();
  });

  it('allows toggling check_for_updates setting and saving it', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByLabelText('Check for new versions')).toBeInTheDocument();
    });

    const checkbox = screen.getByLabelText('Check for new versions') as HTMLInputElement;
    expect(checkbox.checked).toBe(true);

    // Toggle off
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(false);

    // Save changes
    const saveBtn = screen.getByRole('button', { name: 'Save Version Updates' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith({ check_for_updates: false });
    });
  });

  it('allows toggling show_severity_rewrite_markers setting and saving it', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByLabelText('Mark logs whose severity was rewritten by a rule')).toBeInTheDocument();
    });

    const checkbox = screen.getByLabelText('Mark logs whose severity was rewritten by a rule') as HTMLInputElement;
    expect(checkbox.checked).toBe(true);
    expect(screen.queryByRole('button', { name: 'About Appearance' })).toBeNull();

    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(false);

    const saveBtn = screen.getByRole('button', { name: 'Save Appearance' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith({ show_severity_rewrite_markers: false });
    });
  });

  it('discards unsaved Appearance card edits when Discard Appearance changes is clicked', async () => {
    renderWithQuery(<SettingsPanel />);

    await waitFor(() => {
      expect(screen.getByLabelText('Mark logs whose severity was rewritten by a rule')).toBeInTheDocument();
    });

    const checkbox = screen.getByLabelText('Mark logs whose severity was rewritten by a rule') as HTMLInputElement;
    expect(checkbox.checked).toBe(true);
    expect(screen.queryByRole('button', { name: 'About Appearance' })).toBeNull();

    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Discard Appearance changes' }));
    expect(checkbox.checked).toBe(true);
    expect(screen.queryByRole('button', { name: 'Save Appearance' })).toBeNull();
  });

  describe('Appearance theme', () => {
    const themeAttr = () => document.documentElement.dataset.theme;
    const storedTheme = () => window.localStorage.getItem('logshed.theme');

    beforeEach(() => {
      window.localStorage.removeItem('logshed.theme');
      document.documentElement.dataset.theme = 'dark';
    });

    it('shows a picked theme at once and keeps it in this browser on Save, without a server call', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings');
      renderWithQuery(<SettingsPanel />);
      const picker = await screen.findByLabelText('Theme');
      expect(shownValue(picker)).toBe('Dark');
      expect(optionLabels(picker)).toEqual(['Dark', 'Light', 'Follow the device']);

      chooseOption(picker, 'Light');
      expect(themeAttr()).toBe('light');
      expect(storedTheme()).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: 'Save Appearance' }));
      expect(await screen.findByText('Saved')).toBeInTheDocument();
      expect(storedTheme()).toBe('"light"');
      expect(updateSpy).not.toHaveBeenCalled();
      expect(screen.queryByRole('button', { name: 'Save Appearance' })).toBeNull();
    });

    it('saves the theme and the severity marker together', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      renderWithQuery(<SettingsPanel />);
      chooseOption(await screen.findByLabelText('Theme'), 'Follow the device');
      fireEvent.click(screen.getByLabelText('Mark logs whose severity was rewritten by a rule'));

      fireEvent.click(screen.getByRole('button', { name: 'Save Appearance' }));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledWith({ show_severity_rewrite_markers: false }));
      expect(storedTheme()).toBe('"system"');
      // The test browser's device asks for dark
      expect(themeAttr()).toBe('dark');
    });

    it('puts the saved theme back on Discard', async () => {
      window.localStorage.setItem('logshed.theme', '"light"');
      document.documentElement.dataset.theme = 'light';
      renderWithQuery(<SettingsPanel />);
      const picker = await screen.findByLabelText('Theme');
      expect(shownValue(picker)).toBe('Light');

      chooseOption(picker, 'Dark');
      expect(themeAttr()).toBe('dark');
      fireEvent.click(screen.getByRole('button', { name: 'Discard Appearance changes' }));
      expect(themeAttr()).toBe('light');
      expect(shownValue(picker)).toBe('Light');
      expect(storedTheme()).toBe('"light"');
    });

    it('puts the saved theme back when Settings closes with a preview unsaved', async () => {
      const { unmount } = renderWithQuery(<SettingsPanel />);
      chooseOption(await screen.findByLabelText('Theme'), 'Light');
      expect(themeAttr()).toBe('light');
      unmount();
      expect(themeAttr()).toBe('dark');
      expect(storedTheme()).toBeNull();
    });

    it('says the theme was still saved when the server part of the save fails', async () => {
      vi.spyOn(settingsApi, 'updateSettings').mockRejectedValue(new Error('disk full'));
      renderWithQuery(<SettingsPanel />);
      chooseOption(await screen.findByLabelText('Theme'), 'Light');
      fireEvent.click(screen.getByLabelText('Mark logs whose severity was rewritten by a rule'));

      fireEvent.click(screen.getByRole('button', { name: 'Save Appearance' }));
      expect(await screen.findByText('disk full. The theme is saved in this browser.')).toBeInTheDocument();
      expect(storedTheme()).toBe('"light"');
      expect(themeAttr()).toBe('light');
    });

    it('takes a theme saved in another tab, and keeps a preview over it', async () => {
      startTheme();
      const saveInOtherTab = (value: string) => {
        window.localStorage.setItem('logshed.theme', value);
        act(() => {
          window.dispatchEvent(new StorageEvent('storage', { key: 'logshed.theme' }));
        });
      };
      renderWithQuery(<SettingsPanel />);
      const picker = await screen.findByLabelText('Theme');

      saveInOtherTab('"light"');
      expect(shownValue(picker)).toBe('Light');
      expect(themeAttr()).toBe('light');
      expect(screen.queryByRole('button', { name: 'Save Appearance' })).toBeNull();

      chooseOption(picker, 'Dark');
      saveInOtherTab('"system"');
      expect(shownValue(picker)).toBe('Dark');
      expect(themeAttr()).toBe('dark');
      fireEvent.click(screen.getByRole('button', { name: 'Discard Appearance changes' }));
      expect(shownValue(picker)).toBe('Follow the device');
      saveInOtherTab('"dark"');
    });

    it('names Appearance among the unsaved cards while a theme is previewed', async () => {
      const onUnsavedChange = vi.fn();
      renderWithQuery(<SettingsPanel onUnsavedChange={onUnsavedChange} />);
      chooseOption(await screen.findByLabelText('Theme'), 'Light');
      await waitFor(() => expect(onUnsavedChange).toHaveBeenLastCalledWith(['Application (Appearance)']));
    });
  });

  describe('Sub-tabs and route helpers', () => {
    it('maps pathname to corresponding SettingsSubTab and vice versa', () => {
      expect(pathToSettingsSubTab('/settings')).toBe('app');
      expect(pathToSettingsSubTab('/settings/')).toBe('app');
      expect(pathToSettingsSubTab('/settings/app')).toBe('app');
      expect(pathToSettingsSubTab('/settings/sources')).toBe('sources');
      expect(pathToSettingsSubTab('/sources')).toBe('sources');
      expect(pathToSettingsSubTab('/sources/')).toBe('sources');
      expect(pathToSettingsSubTab('/settings/aliases')).toBe('sources');
      expect(pathToSettingsSubTab('/aliases')).toBe('sources');
      expect(pathToSettingsSubTab('/aliases/')).toBe('sources');
      expect(pathToSettingsSubTab('/settings/advanced')).toBe('advanced');
      expect(pathToSettingsSubTab('/settings/security')).toBe('security');
      expect(pathToSettingsSubTab('/settings/api-tokens')).toBe('tokens');

      expect(settingsSubTabToPath('app')).toBe('/settings/app');
      expect(settingsSubTabToPath('sources')).toBe('/settings/sources');
      expect(settingsSubTabToPath('tokens')).toBe('/settings/api-tokens');
      expect(settingsSubTabToPath('advanced')).toBe('/settings/advanced');
      expect(settingsSubTabToPath('security')).toBe('/settings/security');
    });

    it('switches between sub-tabs when tab buttons are clicked', async () => {
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByText('Internal Application Logging')).toBeInTheDocument();
      });

      // Switch to Sources tab (contains both Syslog Host Aliases and Docker Host Endpoints)
      const sourcesTab = screen.getByRole('button', { name: /^Sources$/i });
      fireEvent.click(sourcesTab);

      await waitFor(() => {
        expect(screen.getByText('Syslog Host Aliases')).toBeInTheDocument();
        expect(screen.getByText('Docker Host Endpoints')).toBeInTheDocument();
      });
      expect(screen.queryByText('Internal Application Logging')).toBeNull();

      // Switch to API & MCP Access tab
      const tokensTab = screen.getByRole('button', { name: /^API & MCP Access$/i });
      fireEvent.click(tokensTab);

      await waitFor(() => {
        expect(screen.getByText('External API Access')).toBeInTheDocument();
      });
      expect(screen.queryByText('Syslog Host Aliases')).toBeNull();
      expect(screen.queryByText('Docker Host Endpoints')).toBeNull();

      // Switch to Security tab: single sign-on, network & reverse proxy, and the admin password
      fireEvent.click(screen.getByRole('button', { name: /^Security$/i }));

      await waitFor(() => {
        expect(screen.getByText('Single Sign-On (OIDC)')).toBeInTheDocument();
        expect(screen.getByText('Network & Reverse Proxy')).toBeInTheDocument();
        expect(screen.getByText('Change Admin Password')).toBeInTheDocument();
      });
      expect(screen.queryByText('External API Access')).toBeNull();

      // Switch to Advanced tab
      const advancedTab = screen.getByRole('button', { name: /^Advanced$/i });
      fireEvent.click(advancedTab);

      await waitFor(() => {
        expect(screen.getByText('Advanced System Settings')).toBeInTheDocument();
      });
      expect(screen.queryByText('Change Admin Password')).toBeNull();
      expect(screen.queryByText('About LogShed')).toBeNull();
      expect(screen.queryByText('Syslog Host Aliases')).toBeNull();
      expect(screen.queryByText('External API Access')).toBeNull();
      expect(screen.queryByText('Docker Host Endpoints')).toBeNull();

      // Switch back to Application tab
      const appTab = screen.getByRole('button', { name: /^Application$/i });
      fireEvent.click(appTab);

      await waitFor(() => {
        expect(screen.getByText('Internal Application Logging')).toBeInTheDocument();
        expect(screen.getByText('About LogShed')).toBeInTheDocument();
      });

      // The bar is a named navigation landmark that wraps; only the shown tab is marked current
      const tabBar = screen.getByRole('navigation', { name: 'Settings sections' });
      expect(tabBar).toContainElement(tokensTab);
      // A wrapping row of pills from 768 px (below 768 px it portals into the mobile bottom dock).
      expect(tabBar).toHaveClass('flex-wrap');
      expect(tokensTab).toHaveClass('shrink-0');
      expect(appTab).toHaveAttribute('aria-current', 'page');
      expect(tokensTab).not.toHaveAttribute('aria-current');
      expect(advancedTab).not.toHaveAttribute('aria-current');
    });

    it('shows Daily Digest as its own card, apart from Notification Targets', async () => {
      renderWithQuery(<SettingsPanel />);
      const digest = (await screen.findByRole('heading', { name: 'Daily Digest' })).closest('section');
      const targets = screen.getByRole('heading', { name: /^Notification Targets/ }).closest('section');
      expect(digest).not.toBeNull();
      expect(targets).not.toBeNull();
      expect(digest).not.toBe(targets);
      expect(targets).not.toContainElement(digest);
    });

    it('asks before leaving the API & MCP tab with an unsaved MCP switch', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      const onDirtyChange = vi.fn();
      renderWithQuery(<SettingsPanel initialSubTab="tokens" onDirtyChange={onDirtyChange} />);
      fireEvent.click(await screen.findByLabelText('Enable Model Context Protocol'));
      await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      expect(await screen.findByText(/unsaved change to the MCP setting/i)).toBeInTheDocument();
      expect(screen.queryByText('Advanced System Settings')).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await screen.findByText('Advanced System Settings');
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
      expect(updateSpy).not.toHaveBeenCalled();
    });

    it('a failed Save in the sub-tab question closes it and stays on the tab, with the error at the card', async () => {
      vi.spyOn(settingsApi, 'updateSettings').mockRejectedValue(new Error('disk full'));
      renderWithQuery(<SettingsPanel initialSubTab="tokens" />);
      fireEvent.click(await screen.findByLabelText('Enable Model Context Protocol'));
      await screen.findByRole('button', { name: 'Save MCP' });

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      expect(await screen.findByText('disk full')).toBeInTheDocument();
      expect(screen.queryByText(/unsaved change to the MCP setting/i)).toBeNull();
      expect(screen.queryByText('Advanced System Settings')).toBeNull();
      expect(screen.getByLabelText('Enable Model Context Protocol')).toBeChecked();
    });

    it('initializes on given initialSubTab prop', async () => {
      renderWithQuery(<SettingsPanel initialSubTab="sources" />);

      await waitFor(() => {
        expect(screen.getByText('Syslog Host Aliases')).toBeInTheDocument();
        expect(screen.getByText('Docker Host Endpoints')).toBeInTheDocument();
      });
      expect(screen.queryByText('Internal Application Logging')).toBeNull();
    });

    it('asks before leaving the Application tab with unsaved edits, and Discard & Leave resets them', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      const onDirtyChange = vi.fn();
      renderWithQuery(<SettingsPanel onDirtyChange={onDirtyChange} />);

      await waitFor(() => {
        expect(screen.getByText('Internal Application Logging')).toBeInTheDocument();
      });

      // Disable AI Features (unsaved edit on Application)
      const aiCheckbox = screen.getByRole('checkbox', { name: /Enable AI Features/i });
      expect(aiCheckbox).toBeChecked();
      fireEvent.click(aiCheckbox);
      expect(aiCheckbox).not.toBeChecked();
      await waitFor(() => {
        expect(onDirtyChange).toHaveBeenLastCalledWith(true);
      });

      // Trying to switch to API & MCP Access asks first, naming the edited card
      fireEvent.click(screen.getByRole('button', { name: /API & MCP Access/i }));
      expect(
        await screen.findByText('You have unsaved changes in Application (AI Provider).')
      ).toBeInTheDocument();
      expect(screen.queryByLabelText('Enable Model Context Protocol')).toBeNull();

      // Keep Editing stays on Application with the edit intact
      fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
      await waitFor(() => {
        expect(screen.queryByText(/You have unsaved changes in Application/i)).toBeNull();
      });
      expect(screen.getByRole('checkbox', { name: /Enable AI Features/i })).not.toBeChecked();

      // Discard & Leave discards the Application edit and switches to API & MCP Access
      fireEvent.click(screen.getByRole('button', { name: /API & MCP Access/i }));
      fireEvent.click(await screen.findByRole('button', { name: /Discard & Leave/i }));
      expect(await screen.findByLabelText('Enable Model Context Protocol')).toBeInTheDocument();
      expect(window.location.pathname).toBe('/settings/api-tokens');
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
      expect(updateSpy).not.toHaveBeenCalled();

      // Switching back to Application shows AI enabled again and no unsaved changes
      fireEvent.click(screen.getByRole('button', { name: /^Application$/i }));
      await waitFor(() => {
        expect(screen.getByRole('checkbox', { name: /Enable AI Features/i })).toBeChecked();
      });
      expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
    });

    it('Save & Continue in the Application sub-tab question saves dirty cards and switches', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByLabelText('Internal Log Severity Threshold')).toBeInTheDocument();
      });
      chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);
      fireEvent.click(screen.getByLabelText('Check for new versions'));

      fireEvent.click(screen.getByRole('button', { name: /^Sources$/i }));
      expect(
        await screen.findByText(
          'You have unsaved changes in Application (Internal Application Logging, Version Updates).'
        )
      ).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /Save & Continue/i }));
      await waitFor(() => {
        expect(screen.getByText('Syslog Host Aliases')).toBeInTheDocument();
      });
      expect(updateSpy).toHaveBeenCalledTimes(2);
      expect(updateSpy).toHaveBeenNthCalledWith(1, { internal_log_level: 'ERROR' });
      expect(updateSpy).toHaveBeenNthCalledWith(2, { check_for_updates: false });
    });

    it('a failed Save in the Application sub-tab question closes it, stays on Application, and scrolls to the card', async () => {
      const scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy;
      try {
        const updateSpy = vi.spyOn(settingsApi, 'updateSettings')
          .mockResolvedValueOnce(makeSettingsUpdateResponse({ status: 'ok' }))
          .mockRejectedValueOnce(new Error('disk full'));
        renderWithQuery(<SettingsPanel />);

        await waitFor(() => {
          expect(screen.getByLabelText('Internal Log Severity Threshold')).toBeInTheDocument();
        });
        chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);
        fireEvent.click(screen.getByLabelText('Check for new versions'));

        fireEvent.click(screen.getByRole('button', { name: /^Sources$/i }));
        fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));

        expect(await screen.findByText('disk full')).toBeInTheDocument();
        expect(screen.queryByText(/You have unsaved changes in Application/i)).toBeNull();
        expect(screen.queryByText('Syslog Host Aliases')).toBeNull();
        expect(updateSpy).toHaveBeenCalledTimes(2);
        await waitFor(() => {
          expect(scrollSpy.mock.contexts.map((el) => (el as HTMLElement).dataset.cardSave)).toContain('Version Updates');
        });
      } finally {
        delete (Element.prototype as Partial<Element>).scrollIntoView;
      }
    });

    it('browser back/forward from Application with unsaved edits asks first', async () => {
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByLabelText('Internal Log Severity Threshold')).toBeInTheDocument();
      });
      chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);

      window.history.pushState(null, '', '/settings/sources');
      fireEvent(window, new PopStateEvent('popstate'));

      expect(
        await screen.findByText(
          'You have unsaved changes in Application (Internal Application Logging).'
        )
      ).toBeInTheDocument();
      expect(window.location.pathname).toBe('/settings/app');

      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await waitFor(() => {
        expect(screen.getByText('Syslog Host Aliases')).toBeInTheDocument();
      });
      expect(window.location.pathname).toBe('/settings/sources');
    });
  });

  describe('AI Enablement Toggle and Section Visibility', () => {
    it('hides AI configuration fields and displays advisory notice when ai_enabled is false', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_enabled: false,
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: false,
      }));

      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByText(/Enable AI Features/i)).toBeInTheDocument();
      });

      const aiCheckbox = screen.getByRole('checkbox', { name: /Enable AI Features/i });
      expect(aiCheckbox).not.toBeChecked();

      // What turning AI off does is behind the checkbox's help, and clicking ? does not toggle the checkbox
      expect(helpText('Enable AI Features')).toMatch(/alert rules set to use AI still fire and notify, without the diagnosis/);
      fireEvent.click(screen.getByRole('button', { name: 'About Enable AI Features' }));
      expect(aiCheckbox).not.toBeChecked();

      // AI configuration fields should NOT be rendered
      expect(screen.queryByText(/^AI Provider$/)).toBeNull();
      expect(screen.queryByPlaceholderText('Enter system instructions...')).toBeNull();
    });

    it('toggles AI enablement, reveals fields when checked, and saves ai_enabled setting', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_enabled: false,
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: false,
      }));
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByRole('checkbox', { name: /Enable AI Features/i })).toBeInTheDocument();
      });

      const aiCheckbox = screen.getByRole('checkbox', { name: /Enable AI Features/i });
      expect(aiCheckbox).not.toBeChecked();

      // Check the box
      fireEvent.click(aiCheckbox);
      expect(aiCheckbox).toBeChecked();

      // AI configuration fields should now appear
      await waitFor(() => {
        expect(screen.getByText('AI Provider')).toBeInTheDocument();
        expect(screen.getByPlaceholderText('Enter system instructions...')).toBeInTheDocument();
      });

      // Save changes
      const saveBtn = screen.getByRole('button', { name: 'Save AI Provider' });
      fireEvent.click(saveBtn);

      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith(
          expect.objectContaining({
            ai_enabled: true,
          })
        );
      });
    });

    it('allows editing daily digest settings and saving them with the Daily Digest card Save', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '********',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: true,
        daily_digest_enabled: false,
        daily_digest_channel_id: null,
        daily_digest_schedule_time: '09:00',
      }));
      vi.spyOn(notifApi, 'fetchNotificationChannels').mockResolvedValue([
        {
          id: 1,
          name: 'Homelab Discord',
          url: 'discord://1...9/a...f',
          is_enabled: true,
          created_at: '2026-09-18T12:00:00Z',
          updated_at: '2026-09-18T12:00:00Z',
        },
      ]);
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { name: 'Daily Digest' })).toBeInTheDocument();
      });

      // No unsaved changes initially
      expect(screen.queryByRole('button', { name: 'Save Daily Digest' })).toBeNull();

      // Check daily digest checkbox
      const digestCheckbox = screen.getByLabelText(/Enable 24-hour daily digest rollup/i);
      fireEvent.click(digestCheckbox);
      expect(digestCheckbox).toBeChecked();

      // Its Save is now shown at the card's foot
      const saveBtn = await screen.findByRole('button', { name: 'Save Daily Digest' });
      expect(saveBtn).toBeInTheDocument();

      // Change schedule time
      const timeInput = screen.getByLabelText(/Schedule Time/i);
      expect(timeInput).toHaveAttribute('type', 'time');
      fireEvent.change(timeInput, { target: { value: '18:30' } });

      // Click Save
      fireEvent.click(saveBtn);

      await waitFor(() => {
        // The target was not touched, so it is not sent
        expect(updateSpy).toHaveBeenCalledWith({
          daily_digest_enabled: true,
          daily_digest_schedule_time: '18:30',
        });
      });
    });

    it('keeps a cleared digest schedule time empty with an error instead of snapping back, blocks save while enabled, and still allows turning the digest off', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        daily_digest_enabled: true,
        daily_digest_channel_id: null,
        daily_digest_schedule_time: '09:00',
      }));
      vi.spyOn(notifApi, 'fetchNotificationChannels').mockResolvedValue([]);
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

      renderWithQuery(<SettingsPanel />);
      await waitFor(() => {
        expect(screen.getByRole('heading', { name: 'Daily Digest' })).toBeInTheDocument();
      });

      const timeInput = screen.getByLabelText(/Schedule Time/i) as HTMLInputElement;
      fireEvent.change(timeInput, { target: { value: '' } });
      expect(timeInput.value).toBe('');
      expect(screen.getByText('Choose a time.')).toBeInTheDocument();

      const saveBtn = await screen.findByRole('button', { name: 'Save Daily Digest' });
      fireEvent.click(saveBtn);
      expect(await screen.findByText('Choose a schedule time for the daily digest.')).toBeInTheDocument();
      expect(updateSpy).not.toHaveBeenCalled();

      // Turning the digest off still saves cleanly without sending an empty time
      fireEvent.click(screen.getByLabelText(/Enable 24-hour daily digest rollup/i));
      fireEvent.click(saveBtn);
      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith({ daily_digest_enabled: false });
      });
    });
  });

  describe('AI Provider State Preservation and Key Management', () => {
    it('shows empty API key and placeholder when switching to an unconfigured provider, and restores previous provider state when switching back', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '********',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: true,
        ai_providers_config: {
          gemini: {
            has_api_key: true,
            ai_api_key: '********',
            ai_model: 'gemini-3.7-flash',
            ai_base_url: null,
          },
          openai: {
            has_api_key: false,
            ai_api_key: '',
            ai_model: 'gpt-4o',
            ai_base_url: null,
          },
        },
      }));

      vi.spyOn(aiApi, 'getAiModels').mockImplementation(async (provider) => {
        if (provider === 'openai') {
          return makeAiModelsResponse({
            provider: 'openai',
            models: [],
            has_api_key: false,
            cached_at: null,
            is_live: true,
          });
        }
        return makeAiModelsResponse({
          provider: 'gemini',
          models: [makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' })],
          has_api_key: true,
          cached_at: null,
          is_live: true,
        });
      });

      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });

      const keyInput = screen.getByPlaceholderText(/Enter new API key or leave \*\*\*\*\*\*\*\* to preserve/i) as HTMLInputElement;
      expect(keyInput.value).toBe('********');

      // Switch to OpenAI
      const providerSelect = screen.getByLabelText('AI Provider');
      chooseOption(providerSelect, 'OpenAI');

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI');
      });

      // OpenAI has no configured key: input should be empty and show "Enter API key" placeholder
      const openaiKeyInput = screen.getByPlaceholderText('Enter API key') as HTMLInputElement;
      expect(openaiKeyInput.value).toBe('');

      // Switch back to Google Gemini
      chooseOption(providerSelect, 'Google Gemini');

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });

      // Gemini state restored
      const restoredKeyInput = screen.getByPlaceholderText(/Enter new API key or leave \*\*\*\*\*\*\*\* to preserve/i) as HTMLInputElement;
      expect(restoredKeyInput.value).toBe('********');
    });

    describe('a save sends only what changed', () => {
      const twoProviders: settingsApi.SettingsResponseData = makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '********',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: true,
        ai_providers_config: {
          gemini: { has_api_key: true, ai_api_key: '********', ai_model: 'gemini-3.7-flash', ai_base_url: null },
          openai: { has_api_key: false, ai_api_key: '', ai_model: 'gpt-4o', ai_base_url: null },
        },
      });

      beforeEach(() => {
        vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(twoProviders);
        vi.spyOn(aiApi, 'getAiModels').mockImplementation(async (provider) => (makeAiModelsResponse({
          provider: provider ?? 'gemini',
          models: [],
          has_api_key: provider === 'gemini',
          cached_at: null,
          is_live: true,
        })));
      });

      it('a provider switch sends the new provider with its fields, so the single stored values follow it', async () => {
        const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
        renderWithQuery(<SettingsPanel />);
        await waitFor(() => {
          expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
        });
        chooseOption(screen.getByLabelText('AI Provider'), 'OpenAI');
        fireEvent.click(await screen.findByRole('button', { name: 'Save AI Provider' }));
        await waitFor(() => {
          expect(updateSpy).toHaveBeenCalledWith({
            ai_provider: 'openai',
            ai_model: 'gpt-4o',
            ai_base_url: '',
            ai_api_key: '',
          });
        });
      });

      it('an edit to a provider that is not selected goes in its own entry, with that field only', async () => {
        const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
        renderWithQuery(<SettingsPanel />);
        await waitFor(() => {
          expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
        });
        chooseOption(screen.getByLabelText('AI Provider'), 'OpenAI');
        fireEvent.change(await screen.findByPlaceholderText('Enter API key'), { target: { value: 'sk-new-key' } });
        chooseOption(screen.getByLabelText('AI Provider'), 'Google Gemini');
        await waitFor(() => {
          expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
        });
        fireEvent.click(screen.getByRole('button', { name: 'Save AI Provider' }));
        await waitFor(() => {
          expect(updateSpy).toHaveBeenCalledWith({ ai_providers_config: { openai: { ai_api_key: 'sk-new-key' } } });
        });
      });
    });

    it('clearing the API key and leaving the field only marks the form dirty; Save then clears the stored key', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '********',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: true,
      }));

      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });

      const keyInput = screen.getByPlaceholderText(/Enter new API key or leave \*\*\*\*\*\*\*\* to preserve/i) as HTMLInputElement;
      expect(keyInput.value).toBe('********');

      // Clear input and blur: nothing is saved yet
      fireEvent.change(keyInput, { target: { value: '' } });
      fireEvent.blur(keyInput);
      expect(updateSpy).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole('button', { name: 'Save AI Provider' }));
      await waitFor(() => {
        // Only the emptied key is sent: the provider did not change
        expect(updateSpy).toHaveBeenCalledWith({ ai_api_key: '' });
      });
    });

    it('refreshes models with unsaved API key when Look Up Models is clicked', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'openai',
        ai_model: 'gpt-4o',
        ai_api_key: '',
        ai_base_url: null,
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: false,
      }));

      vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
        provider: 'openai',
        models: [],
        has_api_key: false,
        cached_at: null,
        is_live: true,
      }));

      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI');
      });

      const keyInput = screen.getByPlaceholderText('Enter API key');
      fireEvent.change(keyInput, { target: { value: 'sk-proj-test123456789' } });

      const refreshBtn = screen.getByRole('button', { name: /Look Up Models/i });
      fireEvent.click(refreshBtn);

      await waitFor(() => {
        expect(aiApi.getAiModels).toHaveBeenCalledWith('openai', true, 'sk-proj-test123456789', undefined);
      });
    });
  });

  describe('dirty tracking and save handling', () => {
    const keylessCompatSettings = makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'openai_compatible' as const,
      ai_model: 'llama3.2',
      ai_api_key: '',
      ai_base_url: 'http://ollama.lan:11434/v1',
      internal_log_level: 'WARNING',
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
      ai_providers_config: {
        openai_compatible: {
          has_api_key: true,
          ai_api_key: '',
          ai_model: 'llama3.2',
          ai_base_url: 'http://ollama.lan:11434/v1',
        },
      },
    });

    const twoProviderSettings = makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'gemini' as const,
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      internal_log_level: 'WARNING',
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
      ai_providers_config: {
        gemini: {
          has_api_key: true,
          ai_api_key: '********',
          ai_model: 'gemini-3.7-flash',
          ai_base_url: null,
        },
        openai: {
          has_api_key: true,
          ai_api_key: '********',
          ai_model: 'gpt-4o',
          ai_base_url: null,
        },
      },
    });

    beforeEach(() => {
      vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
        provider: 'openai_compatible',
        models: [],
        has_api_key: true,
        cached_at: null,
        is_live: true,
      }));
    });

    it('a keyless OpenAI-compatible provider loads clean (no save bar, no unload prompt)', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(keylessCompatSettings);
      const onDirtyChange = vi.fn();
      renderWithQuery(<SettingsPanel onDirtyChange={onDirtyChange} />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI-Compatible (Ollama, LM Studio, Groq, Mistral, ...)');
      });

      expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();
      expect(screen.queryByText('Unsaved changes')).toBeNull();
      expect(onDirtyChange).not.toHaveBeenCalledWith(true);
      const event = new Event('beforeunload', { cancelable: true }) as BeforeUnloadEvent;
      window.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(false);
    });

    it('an OpenAI-compatible provider with a stored key loads clean, and typing a new key makes it dirty', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ...keylessCompatSettings,
        ai_api_key: '********',
        ai_providers_config: {
          openai_compatible: {
            ...keylessCompatSettings.ai_providers_config.openai_compatible,
            ai_api_key: '********',
          },
        },
      }));
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI-Compatible (Ollama, LM Studio, Groq, Mistral, ...)');
      });
      expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();

      const keyInput = screen.getByDisplayValue('********');
      fireEvent.change(keyInput, { target: { value: 'new-secret' } });
      expect(screen.getByRole('button', { name: 'Save AI Provider' })).toBeInTheDocument();
    });

    it('typing a key into a keyless OpenAI-compatible provider makes the form dirty', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(keylessCompatSettings);
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI-Compatible (Ollama, LM Studio, Groq, Mistral, ...)');
      });
      const keyInput = screen.getByPlaceholderText(/API key/i);
      fireEvent.change(keyInput, { target: { value: 'typed-key' } });
      expect(screen.getByRole('button', { name: 'Save AI Provider' })).toBeInTheDocument();
    });

    it('a base URL preset fills in the base URL, and a typed preset URL selects it', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(keylessCompatSettings);
      renderWithQuery(<SettingsPanel />);

      const preset = await screen.findByRole('button', { name: /^Base URL preset / });
      const baseUrl = screen.getByLabelText(/^Custom Base URL/i) as HTMLInputElement;
      expect(shownValue(preset)).toBe('Custom');

      chooseOption(preset, 'Mistral');
      expect(baseUrl.value).toBe('https://api.mistral.ai/v1');
      expect(shownValue(preset)).toBe('Mistral');
      expect(screen.getByRole('button', { name: 'Save AI Provider' })).toBeInTheDocument();

      fireEvent.change(baseUrl, { target: { value: 'https://api.groq.com/openai/v1/' } });
      expect(shownValue(preset)).toBe('Groq');

      fireEvent.change(baseUrl, { target: { value: 'http://gpu-box.lan:8000/v1' } });
      expect(shownValue(preset)).toBe('Custom');
    });

    it('an OpenRouter base URL on OpenAI-Compatible keeps working and points to the OpenRouter provider', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(keylessCompatSettings);
      renderWithQuery(<SettingsPanel />);

      const preset = await screen.findByRole('button', { name: /^Base URL preset / });
      const baseUrl = screen.getByLabelText(/^Custom Base URL/i) as HTMLInputElement;
      expect(screen.queryByText(/OpenRouter is now a provider of its own/)).not.toBeInTheDocument();

      fireEvent.change(baseUrl, { target: { value: 'https://openrouter.ai/api/v1' } });
      expect(shownValue(preset)).toBe('Custom');
      expect(screen.getByText(/OpenRouter is now a provider of its own/)).toBeInTheDocument();

      fireEvent.change(baseUrl, { target: { value: 'https://notopenrouter.ai/api/v1' } });
      expect(screen.queryByText(/OpenRouter is now a provider of its own/)).not.toBeInTheDocument();
    });

    it('emptying the base URL saves an empty string instead of null', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(keylessCompatSettings);
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByDisplayValue('http://ollama.lan:11434/v1')).toBeInTheDocument();
      });
      fireEvent.change(screen.getByDisplayValue('http://ollama.lan:11434/v1'), { target: { value: '' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save AI Provider' }));

      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalled();
      });
      // The selected provider's change goes at the top level, and nothing else is sent
      expect(updateSpy.mock.calls[0][0]).toEqual({ ai_base_url: '' });
    });

    it('tells the user when the API key was cleared because the endpoint changed', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(keylessCompatSettings);
      vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({
        status: 'ok',
        ai_api_key_cleared: true,
        ai_api_key_cleared_providers: ['openai_compatible'],
      }));
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(screen.getByDisplayValue('http://ollama.lan:11434/v1')).toBeInTheDocument();
      });
      fireEvent.change(screen.getByDisplayValue('http://ollama.lan:11434/v1'), {
        target: { value: 'http://other.lan:11434/v1' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save AI Provider' }));

      await waitFor(() => {
        expect(screen.getByText(/API key cleared because the endpoint changed/i)).toBeInTheDocument();
      });
    });

    it('clearing the API key is a pending change of the AI card, saved apart from another card\'s edit', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(twoProviderSettings);
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });

      const levelSelect = screen.getByLabelText('Internal Log Severity Threshold');
      chooseOption(levelSelect, /^ERROR /);

      const keyInput = screen.getByDisplayValue('********') as HTMLInputElement;
      fireEvent.change(keyInput, { target: { value: '' } });
      fireEvent.blur(keyInput);

      expect(updateSpy).not.toHaveBeenCalled();
      expect(shownValue(screen.getByLabelText('Internal Log Severity Threshold'))).toMatch(/^ERROR /);
      expect(screen.getByRole('button', { name: 'Save AI Provider' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Save Internal Application Logging' })).toBeInTheDocument();

      // Each card sends only its own fields: the logging edit stays unsaved
      fireEvent.click(screen.getByRole('button', { name: 'Save AI Provider' }));
      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith({ ai_api_key: '' });
      });
      expect(updateSpy).toHaveBeenCalledTimes(1);
      expect(shownValue(screen.getByLabelText('Internal Log Severity Threshold'))).toMatch(/^ERROR /);
      expect(screen.getByRole('button', { name: 'Save Internal Application Logging' })).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Save Internal Application Logging' }));
      await waitFor(() => {
        expect(updateSpy).toHaveBeenLastCalledWith({ internal_log_level: 'ERROR' });
      });
      expect(updateSpy).toHaveBeenCalledTimes(2);
    });

    it('editing a non-active provider counts as an unsaved change', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(twoProviderSettings);
      vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
        provider: 'gemini',
        models: [],
        has_api_key: true,
        cached_at: null,
        is_live: true,
      }));
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });

      chooseOption(screen.getByLabelText('AI Provider'), 'OpenAI');
      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI');
      });
      // Switching provider alone is a change; edit the model, then return to the saved provider.
      fireEvent.change(screen.getByPlaceholderText('gpt-6.1-sol'), { target: { value: 'gpt-4.1' } });
      chooseOption(screen.getByLabelText('AI Provider'), 'Google Gemini');
      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });

      expect(screen.getByRole('button', { name: 'Save AI Provider' })).toBeInTheDocument();
    });

    it('switching providers and back without edits leaves the form clean', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(twoProviderSettings);
      renderWithQuery(<SettingsPanel />);

      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });
      chooseOption(screen.getByLabelText('AI Provider'), 'OpenAI');
      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('OpenAI');
      });
      chooseOption(screen.getByLabelText('AI Provider'), 'Google Gemini');
      await waitFor(() => {
        expect(shownValue(screen.getByLabelText('AI Provider'))).toBe('Google Gemini');
      });
      expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();
    });

    it('forces a fresh settings fetch when the panel mounts', async () => {
      const fetchSpy = vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(twoProviderSettings);
      renderWithQuery(<SettingsPanel />);
      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
      });
      expect(fetchSpy).toHaveBeenCalledWith(true);
    });
  });

  describe('each Application card saves on its own', () => {
    const editLoggingAndUpdates = async () => {
      await waitFor(() => {
        expect(screen.getByLabelText('Internal Log Severity Threshold')).toBeInTheDocument();
      });
      chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);
      fireEvent.click(screen.getByLabelText('Check for new versions'));
    };

    it('Discard on one card puts back only that card', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings');
      renderWithQuery(<SettingsPanel />);
      await editLoggingAndUpdates();

      fireEvent.click(screen.getByRole('button', { name: 'Discard Version Updates changes' }));
      expect(screen.getByLabelText('Check for new versions')).toBeChecked();
      expect(screen.queryByRole('button', { name: 'Save Version Updates' })).toBeNull();
      expect(shownValue(screen.getByLabelText('Internal Log Severity Threshold'))).toMatch(/^ERROR /);
      expect(screen.getByRole('button', { name: 'Save Internal Application Logging' })).toBeInTheDocument();
      expect(updateSpy).not.toHaveBeenCalled();
    });

    it('the leave prompt\'s Save saves every card with edits, one request per card', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
      renderWithQuery(<SettingsPanel saveTriggerRef={saveTriggerRef} />);
      await editLoggingAndUpdates();

      let ok: boolean | undefined;
      await act(async () => {
        ok = await saveTriggerRef.current!();
      });
      expect(ok).toBe(true);
      expect(updateSpy).toHaveBeenCalledTimes(2);
      expect(updateSpy).toHaveBeenNthCalledWith(1, { internal_log_level: 'ERROR' });
      expect(updateSpy).toHaveBeenNthCalledWith(2, { check_for_updates: false });
    });

    it('the leave prompt\'s Save stops at the first card that fails, with the error at that card', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockRejectedValueOnce(new Error('disk full'));
      const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
      renderWithQuery(<SettingsPanel saveTriggerRef={saveTriggerRef} />);
      await editLoggingAndUpdates();

      let ok: boolean | undefined;
      await act(async () => {
        ok = await saveTriggerRef.current!();
      });
      expect(ok).toBe(false);
      expect(updateSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByText('disk full')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Save Version Updates' })).toBeInTheDocument();
    });

    it('a failed Application card save from the leave prompt scrolls the failing card into view', async () => {
      const scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy;
      try {
        const updateSpy = vi.spyOn(settingsApi, 'updateSettings')
          .mockResolvedValueOnce(makeSettingsUpdateResponse({ status: 'ok' }))
          .mockRejectedValueOnce(new Error('disk full'));
        const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
        renderWithQuery(<SettingsPanel saveTriggerRef={saveTriggerRef} />);
        await editLoggingAndUpdates();

        let ok: boolean | undefined;
        await act(async () => {
          ok = await saveTriggerRef.current!();
        });
        expect(ok).toBe(false);
        expect(updateSpy).toHaveBeenCalledTimes(2);
        expect(updateSpy).toHaveBeenNthCalledWith(1, { internal_log_level: 'ERROR' });
        expect(updateSpy).toHaveBeenNthCalledWith(2, { check_for_updates: false });
        expect(await screen.findByText('disk full')).toBeInTheDocument();
        await waitFor(() => {
          expect(scrollSpy.mock.contexts.map((el) => (el as HTMLElement).dataset.cardSave)).toContain('Version Updates');
        });
      } finally {
        delete (Element.prototype as Partial<Element>).scrollIntoView;
      }
    });

    it('a save whose reload fails says so in place of Saved', async () => {
      vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      renderWithQuery(<SettingsPanel />);
      await editLoggingAndUpdates();
      vi.spyOn(settingsApi, 'fetchSettings').mockRejectedValue(new Error('network down'));

      fireEvent.click(screen.getByRole('button', { name: 'Save Version Updates' }));
      expect(await screen.findByText(/^Saved, but the settings could not be loaded again/)).toBeInTheDocument();
      expect(screen.queryByText('Saved')).toBeNull();
    });
  });

  describe('other sub-tabs dirty tracking and save', () => {
    const mcpSettings = makeSystemSettings({
      ai_enabled: true,
      ai_provider: 'gemini' as const,
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      internal_log_level: 'WARNING',
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
      enable_mcp: false,
    });

    it('discarding on Application then discarding on API & MCP leaves both tabs clean', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(mcpSettings);
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      const onDirtyChange = vi.fn();
      renderWithQuery(<SettingsPanel onDirtyChange={onDirtyChange} />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
      });
      fireEvent.click(screen.getByRole('checkbox', { name: /Enable AI Features/i }));
      await waitFor(() => {
        expect(onDirtyChange).toHaveBeenLastCalledWith(true);
      });

      // Leaving Application asks first; Discard & Leave resets AI and switches to API & MCP Access
      fireEvent.click(screen.getByRole('button', { name: /API & MCP Access/i }));
      expect(await screen.findByText(/Application \(AI Provider\)/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      const mcpBox = await screen.findByLabelText('Enable Model Context Protocol');
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);

      // Enable MCP then switch to Sources and Discard & Leave
      fireEvent.click(mcpBox);
      await waitFor(() => {
        expect(onDirtyChange).toHaveBeenLastCalledWith(true);
      });
      fireEvent.click(screen.getByRole('button', { name: /^Sources$/i }));
      expect(await screen.findByText(/unsaved change to the MCP setting/i)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await screen.findByText('Syslog Host Aliases');
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);

      // Returning to Application shows AI still enabled with no unsaved changes
      fireEvent.click(screen.getByRole('button', { name: /^Application$/i }));
      await waitFor(() => {
        expect(screen.getByRole('checkbox', { name: /Enable AI Features/i })).toBeChecked();
      });
      expect(screen.queryByRole('button', { name: 'Save AI Provider' })).toBeNull();
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
      expect(updateSpy).not.toHaveBeenCalled();
    });

    it('Advanced edits are reported as dirty and saved through saveTriggerRef', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ...mcpSettings,
        ai_timeout: 45,
        app_url: '',
        trusted_proxies: '',
        syslog_max_tcp_connections: 250,
        syslog_tcp_inactivity_timeout: 0,
      }));
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      const onDirtyChange = vi.fn();
      const saveTriggerRef = { current: null } as React.MutableRefObject<(() => Promise<boolean>) | null>;
      renderWithQuery(<SettingsPanel onDirtyChange={onDirtyChange} saveTriggerRef={saveTriggerRef} />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
      });
      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      await waitFor(() => {
        expect(screen.getByDisplayValue('45')).toBeInTheDocument();
      });
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);

      fireEvent.change(screen.getByDisplayValue('45'), { target: { value: '60' } });
      await waitFor(() => {
        expect(onDirtyChange).toHaveBeenLastCalledWith(true);
      });

      expect(saveTriggerRef.current).not.toBeNull();
      let saved = false;
      await waitFor(async () => {
        saved = await saveTriggerRef.current!();
      });
      expect(saved).toBe(true);
      expect(updateSpy).toHaveBeenCalledWith(expect.objectContaining({ ai_timeout: 60 }));
    });

    it('shows Public Instance URL on the Application tab and saves its trimmed value', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ...mcpSettings,
        app_url: 'https://logs.example.com',
      }));
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      renderWithQuery(<SettingsPanel />);

      const input = await screen.findByLabelText('Public Instance URL');
      expect(input).toHaveValue('https://logs.example.com');
      expect(input.className).toContain('font-mono');

      fireEvent.change(input, { target: { value: '  https://logs2.example.com  ' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save Public Instance URL' }));
      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith({ app_url: 'https://logs2.example.com' });
      });
    });

    it('tracks unsaved changes across both Single Sign-On and Network & Reverse Proxy on Security', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ...mcpSettings,
        trusted_proxies: '',
        oidc: makeOidcSettings({ oidc_enabled: true, enabled: true, issuer_url: 'https://auth.example.com', client_id: 'logshed' }),
      }));
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      const onDirtyChange = vi.fn();
      const onUnsavedChange = vi.fn();
      renderWithQuery(
        <SettingsPanel initialSubTab="security" onDirtyChange={onDirtyChange} onUnsavedChange={onUnsavedChange} />,
      );

      fireEvent.change(await screen.findByLabelText('Allowed Groups'), { target: { value: 'admins' } });
      fireEvent.change(screen.getByLabelText('Trusted Reverse Proxies'), { target: { value: '172.18.0.5' } });
      await waitFor(() => {
        expect(onDirtyChange).toHaveBeenLastCalledWith(true);
        expect(onUnsavedChange).toHaveBeenLastCalledWith(['Security (Single Sign-On, Network & Reverse Proxy)']);
      });

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      expect(
        await screen.findByText('You have unsaved changes in Security (Single Sign-On, Network & Reverse Proxy).'),
      ).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /Save & Continue/i }));
      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith({ oidc_allowed_groups: 'admins' });
        expect(updateSpy).toHaveBeenCalledWith({ trusted_proxies: '172.18.0.5' });
        expect(screen.getByText('Advanced System Settings')).toBeInTheDocument();
      });
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
    });

    it('stays on Security when Save & Continue fails on a Security card, and Discard & Leave switches cleanly', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ...mcpSettings,
        trusted_proxies: '',
        oidc: makeOidcSettings({ oidc_enabled: true, enabled: true, issuer_url: 'https://auth.example.com', client_id: 'logshed' }),
      }));
      vi.spyOn(settingsApi, 'updateSettings')
        .mockResolvedValueOnce(makeSettingsUpdateResponse({ status: 'ok' }))
        .mockRejectedValueOnce(new Error('invalid CIDR'));
      const onDirtyChange = vi.fn();
      renderWithQuery(<SettingsPanel initialSubTab="security" onDirtyChange={onDirtyChange} />);

      fireEvent.change(await screen.findByLabelText('Allowed Groups'), { target: { value: 'admins' } });
      fireEvent.change(screen.getByLabelText('Trusted Reverse Proxies'), { target: { value: 'not-a-cidr' } });

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      expect(await screen.findByText('invalid CIDR')).toBeInTheDocument();
      expect(screen.queryByText('Advanced System Settings')).toBeNull();
      expect(screen.getByLabelText('Trusted Reverse Proxies')).toHaveValue('not-a-cidr');

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      fireEvent.click(await screen.findByRole('button', { name: /Discard & Leave/i }));
      await screen.findByText('Advanced System Settings');
      expect(onDirtyChange).toHaveBeenLastCalledWith(false);
    });
  });
});

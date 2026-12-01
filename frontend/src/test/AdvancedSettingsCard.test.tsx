import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { AdvancedSettingsCard } from '../components/settings/AdvancedSettingsCard.tsx';
import * as settingsApi from '../api/settings.ts';
import { SystemSettings } from '../types.ts';
import { chooseOption, optionLabels, shownValue } from './selectDropdownHelpers.ts';
import { makeSettingsUpdateResponse, makeSystemSettings } from './apiFixtures.ts';

vi.mock('../api/settings.ts', () => ({
  updateSettings: vi.fn(),
  fetchSettings: vi.fn(),
}));

const mockBaseSettings: SystemSettings = makeSystemSettings({
  ai_provider: 'gemini',
  ai_model: 'gemini-3.7-flash',
  ai_fallback_models: '',
  ai_base_url: null,
  ai_system_prompt: 'System prompt',
  retention_days: 14,
  max_retention_days: 30,
  retention_overridden: false,
  internal_log_level: 'WARNING',
  check_for_updates: true,
  maintenance_until: null,
  ai_timeout: 45.0,
  ai_thinking_level: 'low',
  app_url: 'https://logshed.lan',
  allow_private_notification_targets: true,
  trusted_proxies: '172.16.0.0/12',
  trust_docker_proxies: false,
  cookie_secure: false,
  syslog_max_tcp_connections: 250,
  syslog_tcp_inactivity_timeout: 0.0,
  enable_mcp: true,
});

describe('AdvancedSettingsCard Component', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders with populated setting values', () => {
    render(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={vi.fn()}
      />
    );

    expect(screen.getByDisplayValue('45')).toBeInTheDocument();
    expect(shownValue(screen.getByLabelText('Thinking Level'))).toBe('Low (default)');
    expect(screen.getByDisplayValue('https://logshed.lan')).toBeInTheDocument();
    expect(screen.getByDisplayValue('172.16.0.0/12')).toBeInTheDocument();
    expect(screen.getByDisplayValue('250')).toBeInTheDocument();
  });

  it('detects dirty state when an input is edited, displaying floating save bar', async () => {
    const onSaved = vi.fn();
    const onDirty = vi.fn();
    vi.mocked(settingsApi.updateSettings).mockResolvedValueOnce(makeSettingsUpdateResponse({
      status: 'ok',
    }));

    render(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={onSaved}
        onDirtyChange={onDirty}
      />
    );

    // Initial state: not dirty, floating bar is not visible
    expect(screen.queryByLabelText(/Unsaved changes bar/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Save Changes/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Discard/i })).not.toBeInTheDocument();

    // Edit AI timeout
    const timeoutInput = screen.getByDisplayValue('45');
    fireEvent.change(timeoutInput, { target: { value: '60' } });

    // Now dirty: floating bar appears with Discard and Save Changes
    expect(screen.getByLabelText(/Unsaved changes bar/i)).toBeInTheDocument();
    expect(screen.getByText(/You have unsaved changes/i)).toBeInTheDocument();
    const saveButton = screen.getByRole('button', { name: /Save Changes/i });
    const discardButton = screen.getByRole('button', { name: /Discard/i });
    expect(saveButton).toBeInTheDocument();
    expect(discardButton).toBeInTheDocument();

    // Click Save Changes
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(settingsApi.updateSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          ai_timeout: 60,
        })
      );
      expect(onSaved).toHaveBeenCalled();
      expect(screen.getByText(/Settings saved successfully!/i)).toBeInTheDocument();
    });
  });

  it('offers the thinking levels and saves only the chosen level', async () => {
    const onSaved = vi.fn();
    vi.mocked(settingsApi.updateSettings).mockResolvedValueOnce(makeSettingsUpdateResponse({ status: 'ok' }));

    render(<AdvancedSettingsCard settings={mockBaseSettings} onSettingsSaved={onSaved} />);

    const select = screen.getByLabelText('Thinking Level');
    expect(optionLabels(select)).toEqual(['Off (or the lowest level)', 'Low (default)', 'Medium', 'High']);

    chooseOption(select, 'Off (or the lowest level)');
    fireEvent.click(screen.getByRole('button', { name: /Save Changes/i }));

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(settingsApi.updateSettings).toHaveBeenCalledWith({ ai_thinking_level: 'off' });
  });

  it('shows the low level when the server sends none', () => {
    const { ai_thinking_level: _omitted, ...withoutLevel } = mockBaseSettings;
    render(<AdvancedSettingsCard settings={withoutLevel as SystemSettings} onSettingsSaved={vi.fn()} />);
    expect(shownValue(screen.getByLabelText('Thinking Level'))).toBe('Low (default)');
    expect(screen.queryByLabelText(/Unsaved changes bar/i)).not.toBeInTheDocument();
  });

  it('discards changes when Discard button is clicked', () => {
    render(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={vi.fn()}
      />
    );

    // Initial state: no floating bar
    expect(screen.queryByLabelText(/Unsaved changes bar/i)).not.toBeInTheDocument();

    const timeoutInput = screen.getByDisplayValue('45');
    fireEvent.change(timeoutInput, { target: { value: '99' } });
    expect(screen.getByDisplayValue('99')).toBeInTheDocument();

    const discardButton = screen.getByRole('button', { name: /Discard/i });
    expect(discardButton).toBeInTheDocument();
    fireEvent.click(discardButton);

    // Reverts back to initial 45 and floating bar is dismissed
    expect(screen.getByDisplayValue('45')).toBeInTheDocument();
    expect(screen.queryByLabelText(/Unsaved changes bar/i)).not.toBeInTheDocument();
  });

  it('only sends modified fields when toggling proxy trust', async () => {
    const onSaved = vi.fn();
    vi.mocked(settingsApi.updateSettings).mockResolvedValueOnce(makeSettingsUpdateResponse({
      status: 'ok',
    }));

    render(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={onSaved}
      />
    );

    const trustCheckbox = screen.getByLabelText(/Trust Docker Bridge Networks/i);
    fireEvent.click(trustCheckbox);

    const saveButton = screen.getByRole('button', { name: /Save Changes/i });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(settingsApi.updateSettings).toHaveBeenCalledWith({
        trust_docker_proxies: true,
      });
      expect(onSaved).toHaveBeenCalled();
    });
  });

  it('exposes its save through saveTriggerRef, resolving true on success and false on failure', async () => {
    const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
    const onSaved = vi.fn();
    vi.mocked(settingsApi.updateSettings).mockResolvedValueOnce(makeSettingsUpdateResponse({ status: 'ok' }));

    render(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={onSaved}
        saveTriggerRef={saveTriggerRef}
      />
    );

    expect(saveTriggerRef.current).not.toBeNull();
    fireEvent.change(screen.getByDisplayValue('45'), { target: { value: '75' } });

    let ok: boolean | undefined;
    await waitFor(async () => {
      ok = await saveTriggerRef.current!();
    });
    expect(ok).toBe(true);
    expect(settingsApi.updateSettings).toHaveBeenCalledWith(expect.objectContaining({ ai_timeout: 75 }));
    expect(onSaved).toHaveBeenCalled();

    vi.mocked(settingsApi.updateSettings).mockRejectedValueOnce(new Error('boom'));
    fireEvent.change(screen.getByDisplayValue('75'), { target: { value: '80' } });
    let failed: boolean | undefined;
    await waitFor(async () => {
      failed = await saveTriggerRef.current!();
    });
    expect(failed).toBe(false);
  });
});

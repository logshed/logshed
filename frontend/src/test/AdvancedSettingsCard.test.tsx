import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithQuery } from './queryClient.tsx';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { AdvancedSettingsCard } from '../components/settings/AdvancedSettingsCard.tsx';
import * as settingsApi from '../api/settings.ts';
import { SystemSettings } from '../types.ts';
import { makeSettingsUpdateResponse, makeSystemSettings } from './apiFixtures.ts';

vi.mock('../api/settings.ts', () => ({
  updateSettings: vi.fn(),
  fetchSettings: vi.fn(),
}));

const mockBaseSettings: SystemSettings = makeSystemSettings({
  ai_provider: 'gemini',
  ai_model: 'gemini-3.7-flash',
  ai_base_url: null,
  ai_system_prompt: 'System prompt',
  retention_days: 14,
  max_retention_days: 30,
  retention_overridden: false,
  internal_log_level: 'WARNING',
  check_for_updates: true,
  show_severity_rewrite_markers: true,
  maintenance_until: null,
  ai_timeout: 45.0,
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
    renderWithQuery(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={vi.fn()}
      />
    );

    expect(screen.getByDisplayValue('45')).toBeInTheDocument();
    expect(screen.getByDisplayValue('https://logshed.lan')).toBeInTheDocument();
    expect(screen.getByDisplayValue('172.16.0.0/12')).toBeInTheDocument();
    expect(screen.getByDisplayValue('250')).toBeInTheDocument();
  });

  it('shows Save and Discard at the card foot once a field is edited, and saves it', async () => {
    const onSaved = vi.fn();
    const onDirty = vi.fn();
    vi.mocked(settingsApi.updateSettings).mockResolvedValueOnce(makeSettingsUpdateResponse({
      status: 'ok',
    }));

    renderWithQuery(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={onSaved}
        onDirtyChange={onDirty}
      />
    );

    // Initial state: not dirty, so the card shows no Save or Discard
    expect(screen.queryByRole('button', { name: 'Save Advanced System Settings' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Discard/i })).not.toBeInTheDocument();

    // Edit AI timeout
    const timeoutInput = screen.getByDisplayValue('45');
    fireEvent.change(timeoutInput, { target: { value: '60' } });

    // Now dirty: Discard and Save appear at the card's foot
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
    const saveButton = screen.getByRole('button', { name: 'Save Advanced System Settings' });
    const discardButton = screen.getByRole('button', { name: 'Discard Advanced System Settings changes' });
    expect(saveButton).toBeInTheDocument();
    expect(discardButton).toBeInTheDocument();

    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(settingsApi.updateSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          ai_timeout: 60,
        })
      );
      expect(onSaved).toHaveBeenCalled();
      expect(screen.getByRole('status')).toHaveTextContent('Saved');
    });
  });

  it('has no thinking level field', () => {
    renderWithQuery(<AdvancedSettingsCard settings={mockBaseSettings} onSettingsSaved={vi.fn()} />);
    expect(screen.queryByLabelText('Thinking Level')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Request Timeout (seconds)')).toBeInTheDocument();
  });

  it('writes number boxes in the normal font and the URL and proxy list in monospace', () => {
    renderWithQuery(<AdvancedSettingsCard settings={mockBaseSettings} onSettingsSaved={vi.fn()} />);
    for (const label of ['Request Timeout (seconds)', 'Max Concurrent TCP Connections', 'Client Inactivity Timeout (seconds)']) {
      expect(screen.getByLabelText(label).className).not.toContain('font-mono');
    }
    for (const label of ['Public Instance URL', 'Trusted Reverse Proxies']) {
      expect(screen.getByLabelText(label).className).toContain('font-mono');
    }
  });

  it('discards changes when Discard button is clicked', () => {
    renderWithQuery(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={vi.fn()}
      />
    );

    // Initial state: no Discard
    expect(screen.queryByRole('button', { name: /Discard/i })).not.toBeInTheDocument();

    const timeoutInput = screen.getByDisplayValue('45');
    fireEvent.change(timeoutInput, { target: { value: '99' } });
    expect(screen.getByDisplayValue('99')).toBeInTheDocument();

    const discardButton = screen.getByRole('button', { name: /Discard/i });
    expect(discardButton).toBeInTheDocument();
    fireEvent.click(discardButton);

    // Reverts back to initial 45, and the buttons go
    expect(screen.getByDisplayValue('45')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Discard/i })).not.toBeInTheDocument();
    expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
  });

  it('only sends modified fields when toggling proxy trust', async () => {
    const onSaved = vi.fn();
    vi.mocked(settingsApi.updateSettings).mockResolvedValueOnce(makeSettingsUpdateResponse({
      status: 'ok',
    }));

    renderWithQuery(
      <AdvancedSettingsCard
        settings={mockBaseSettings}
        onSettingsSaved={onSaved}
      />
    );

    const trustCheckbox = screen.getByLabelText(/^Trust Docker Bridge Networks/i);
    fireEvent.click(trustCheckbox);

    fireEvent.click(screen.getByRole('button', { name: 'Save Advanced System Settings' }));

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

    renderWithQuery(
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

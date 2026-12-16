import { screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderWithQuery } from './queryClient.tsx';
import { NetworkProxyCard } from '../components/settings/NetworkProxyCard.tsx';
import * as settingsApi from '../api/settings.ts';
import { makeSettingsUpdateResponse, makeSystemSettings } from './apiFixtures.ts';

vi.mock('../api/settings.ts', () => ({
  updateSettings: vi.fn(),
  fetchSettings: vi.fn(),
}));

const baseSettings = makeSystemSettings({
  trusted_proxies: '172.16.0.0/12',
  trust_docker_proxies: false,
  cookie_secure: false,
});

describe('NetworkProxyCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(settingsApi.updateSettings).mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
  });

  it('renders populated values with Trusted Reverse Proxies in monospace', () => {
    renderWithQuery(<NetworkProxyCard settings={baseSettings} onSettingsSaved={vi.fn()} />);
    const proxiesInput = screen.getByLabelText('Trusted Reverse Proxies');
    expect(proxiesInput).toHaveValue('172.16.0.0/12');
    expect(proxiesInput.className).toContain('font-mono');
    expect(screen.getByLabelText('Trust Docker Bridge Networks')).not.toBeChecked();
    expect(screen.getByLabelText('Force Secure Session Cookies')).not.toBeChecked();
  });

  it('only sends modified fields when saving and discards edits cleanly', async () => {
    const onSaved = vi.fn();
    const onDirty = vi.fn();
    renderWithQuery(
      <NetworkProxyCard settings={baseSettings} onSettingsSaved={onSaved} onDirtyChange={onDirty} />,
    );

    expect(screen.queryByRole('button', { name: 'Save Network & Reverse Proxy' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Trust Docker Bridge Networks'));
    await waitFor(() => expect(onDirty).toHaveBeenLastCalledWith(true));

    fireEvent.click(screen.getByRole('button', { name: 'Save Network & Reverse Proxy' }));
    await waitFor(() => {
      expect(settingsApi.updateSettings).toHaveBeenCalledWith({ trust_docker_proxies: true });
      expect(onSaved).toHaveBeenCalled();
    });

    fireEvent.change(screen.getByLabelText('Trusted Reverse Proxies'), { target: { value: '10.0.0.1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Discard Network & Reverse Proxy changes' }));
    expect(screen.getByLabelText('Trusted Reverse Proxies')).toHaveValue('172.16.0.0/12');
  });

  it('exposes its save through saveTriggerRef, resolving true on success and false on failure', async () => {
    const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
    const onSaved = vi.fn();
    renderWithQuery(
      <NetworkProxyCard settings={baseSettings} onSettingsSaved={onSaved} saveTriggerRef={saveTriggerRef} />,
    );

    fireEvent.change(screen.getByLabelText('Trusted Reverse Proxies'), { target: { value: ' 10.0.0.5 ' } });
    let ok: boolean | undefined;
    await waitFor(async () => {
      ok = await saveTriggerRef.current!();
    });
    expect(ok).toBe(true);
    expect(settingsApi.updateSettings).toHaveBeenCalledWith({ trusted_proxies: '10.0.0.5' });

    vi.mocked(settingsApi.updateSettings).mockRejectedValueOnce(new Error('failed'));
    fireEvent.click(screen.getByLabelText('Force Secure Session Cookies'));
    let failed: boolean | undefined;
    await waitFor(async () => {
      failed = await saveTriggerRef.current!();
    });
    expect(failed).toBe(false);
  });
});

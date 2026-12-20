import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { StoragePanel, pathToStorageSubTab } from '../components/storage/StoragePanel.tsx';
import * as settingsApi from '../api/settings.ts';
import * as systemApi from '../api/system.ts';
import * as logsApi from '../api/logs.ts';
import * as backupsApi from '../api/backups.ts';
import { makeStorageInsights, makeBackupJob, makeBackupSchedule, makeLogFacetsResponse, makeSettingsUpdateResponse, makeStorageMetricsResponse, makeSystemSettings } from './apiFixtures.ts';

describe('StoragePanel Component', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({
      sources: ['host-1'],
      apps: ['app-1'],
      host_to_apps: {},
      app_to_hosts: {},
    }));
    vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({
      matched_count: 0,
    });
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
    }));

    vi.spyOn(systemApi, 'fetchStorageMetrics').mockResolvedValue(makeStorageMetricsResponse({
      db_size_bytes: 18247000000,
      disk_free_bytes: 450000000000,
      disk_total_bytes: 1000000000000,
      backups_size_bytes: 3 * 1024 ** 3,
      backups_count: 2,
      history: [],
    }));
    vi.spyOn(backupsApi, 'fetchBackups').mockResolvedValue({ backups: [], total_size_bytes: 0 });
    vi.spyOn(backupsApi, 'fetchBackupJob').mockResolvedValue(makeBackupJob({ state: 'idle', done: 0, total: 0 }));
    vi.spyOn(backupsApi, 'fetchBackupSchedule').mockResolvedValue(makeBackupSchedule());
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue({ as_of: '2026-11-15T12:05:00+00:00', since: null, total: 0, hosts: [], apps: [] });
  });

  it('shows backups as their own line and the backups card between retention and the trend chart', async () => {
    render(<StoragePanel />);
    expect(await screen.findByTestId('backups-size-display')).toHaveTextContent('Backups: 3 GB');
    const card = await screen.findByTestId('database-backups-card');
    const retention = screen.getByText(/Log Retention Policy/i);
    expect(retention.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(await screen.findByText('No backups yet.')).toBeInTheDocument();
  });

  it('lists the day files below the trend chart, above Targeted Log Deletion', async () => {
    vi.spyOn(systemApi, 'fetchStorageMetrics').mockResolvedValue(makeStorageMetricsResponse({
      db_size_bytes: 3 * 1024 ** 3,
      main_db_size_bytes: 1024 ** 3,
      day_files_size_bytes: 2 * 1024 ** 3,
      disk_free_bytes: 450000000000,
      disk_total_bytes: 1000000000000,
      retention_days: 14,
      log_files: [
        { day: '2026-11-13', file_name: 'logs-2026-11-13-UTC.db', state: 'open', logs: 5, size_bytes: 1024 ** 3, expires_at: '2026-11-28T00:00:00+00:00' },
        { day: '2026-11-12', file_name: 'logs-2026-11-12-UTC.db', state: 'sealed', logs: 9, size_bytes: 1024 ** 3, expires_at: '2026-11-27T00:00:00+00:00' },
      ],
      history: [],
    }));
    render(<StoragePanel />);
    const card = await screen.findByTestId('log-files-card');
    expect(screen.getByTestId('db-split-display')).toHaveTextContent('logs.db 1 GB + 2 day files 2 GB');
    const following = (a: Node, b: Node) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(following(screen.getByTestId('database-backups-card'), card)).toBe(true);
    expect(following(screen.getByText('Storage & Volume Trend'), card)).toBe(true);
    expect(following(card, screen.getByText('Targeted Log Deletion'))).toBe(true);
  });

  it('locks retention and the backup switch the environment sets', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      retention_days: 60,
      max_retention_days: 60,
      backup_before_migration: false,
      env_overrides: { retention_days: 'MAX_RETENTION_DAYS', backup_before_migration: 'AUTO_BACKUP_ON_MIGRATION' },
    }));
    render(<StoragePanel />);
    await waitFor(() => expect(screen.getAllByTestId('env-lock')).toHaveLength(2));
    expect(screen.getAllByTestId('env-lock').map((b) => b.textContent)).toEqual([
      'Locked by MAX_RETENTION_DAYS',
      'Locked by AUTO_BACKUP_ON_MIGRATION',
    ]);
    expect(screen.getByRole('slider')).toBeDisabled();
    expect(screen.getByRole('checkbox', { name: 'Back up the database before upgrades' })).toBeDisabled();
  });

  it('renders storage metrics, retention slider, and storage trend chart', async () => {
    render(<StoragePanel />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Storage \/ / })).toBeInTheDocument();
    });

    expect(screen.getByTestId('db-size-display')).toHaveTextContent('16.99 GB');
    expect(screen.getByTestId('disk-free-display')).toHaveTextContent('419.1 GB');
    expect(screen.getByText(/Log Retention Policy/i)).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: /Targeted Log Deletion/i })).toBeInTheDocument();
  });

  it('forces a fresh settings fetch when the panel mounts', async () => {
    const fetchSpy = vi.spyOn(settingsApi, 'fetchSettings');
    render(<StoragePanel />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Storage \/ / })).toBeInTheDocument();
    });
    expect(fetchSpy).toHaveBeenCalledWith(true);
  });

  it('updates retention policy through RetentionSlider', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    render(<StoragePanel />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Storage \/ / })).toBeInTheDocument();
    });
    // The slider copies the stored retention in an effect after it mounts; let that run first, or a
    // slow runner can apply it after the change below and put the slider back to 14
    await act(async () => {});

    const slider = screen.getByRole('slider');
    fireEvent.change(slider, { target: { value: '21' } });
    expect(slider).toHaveValue('21');

    const saveBtn = screen.getByRole('button', { name: 'Save Log Retention Policy' });
    await waitFor(() => {
      expect(saveBtn).not.toBeDisabled();
    });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith({ retention_days: 21 });
    });
  });

  it('renders error message when loading settings or metrics fails', async () => {
    vi.spyOn(systemApi, 'fetchStorageMetrics').mockRejectedValue(new Error('Storage disk unreadable'));

    render(<StoragePanel />);

    await waitFor(() => {
      expect(screen.getByText(/Storage disk unreadable/i)).toBeInTheDocument();
    });
  });

  it('does not render standalone Purge Now or Compact Database buttons', async () => {
    render(<StoragePanel />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Storage \/ / })).toBeInTheDocument();
    });

    expect(screen.queryByRole('button', { name: /Compact Database/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Purge Expired Logs & History Now/i })).not.toBeInTheDocument();
  });

  it('reads the sub-tab from the path', () => {
    expect(pathToStorageSubTab('/storage')).toBe('overview');
    expect(pathToStorageSubTab('/storage/Insights/')).toBe('insights');
    expect(pathToStorageSubTab('/storage/other')).toBe('overview');
  });

  it('switches to Insights at /storage/insights, keeps the overview mounted, and goes Back', async () => {
    window.history.replaceState(null, '', '/storage');
    const insights = vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(makeStorageInsights());
    render(<StoragePanel />);
    const nav = await screen.findByRole('navigation', { name: 'Storage sections' });
    expect(screen.getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
    expect(insights).not.toHaveBeenCalled();

    fireEvent.click(within(nav).getByRole('button', { name: 'Insights' }));

    expect(window.location.pathname).toBe('/storage/insights');
    expect(await screen.findByText('No logs stored yet. The charts fill in as logs arrive.')).toBeInTheDocument();
    expect(screen.getByText(/Log Retention Policy/i).closest('section[hidden]')).not.toBeNull();

    await act(async () => {
      window.history.back();
      await new Promise((resolve) => window.addEventListener('popstate', resolve, { once: true }));
    });
    expect(window.location.pathname).toBe('/storage');
    expect(screen.getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByText('No logs stored yet. The charts fill in as logs arrive.')).toBeNull();
  });

  describe('an unsaved slider move asks before the other sub-tab', () => {
    const moveSlider = async () => {
      window.history.replaceState(null, '', '/storage');
      vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(makeStorageInsights());
      const onUnsavedChange = vi.fn();
      render(<StoragePanel onUnsavedChange={onUnsavedChange} />);
      await screen.findByRole('navigation', { name: 'Storage sections' });
      await act(async () => {});
      fireEvent.change(screen.getByRole('slider'), { target: { value: '21' } });
      await waitFor(() => expect(onUnsavedChange).toHaveBeenLastCalledWith(['Log Retention Policy']));
      return onUnsavedChange;
    };
    const clickInsights = () =>
      fireEvent.click(within(screen.getByRole('navigation', { name: 'Storage sections' })).getByRole('button', { name: 'Insights' }));
    const question = 'You have unsaved changes in Log Retention Policy.';

    it('Keep Editing stays on Overview with the move', async () => {
      await moveSlider();
      clickInsights();
      expect(await screen.findByText(question)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
      expect(window.location.pathname).toBe('/storage');
      expect(screen.getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
      expect(screen.getByRole('slider')).toHaveValue('21');
    });

    it('Discard & Leave puts the slider back and shows Insights', async () => {
      const onUnsavedChange = await moveSlider();
      clickInsights();
      fireEvent.click(await screen.findByRole('button', { name: /Discard & Leave/i }));
      expect(window.location.pathname).toBe('/storage/insights');
      await waitFor(() => expect(onUnsavedChange).toHaveBeenLastCalledWith([]));
      expect(screen.getByRole('slider', { hidden: true })).toHaveValue('14');
      // Back to Overview is not held back now nothing is unsaved
      fireEvent.click(screen.getByRole('button', { name: 'Overview' }));
      expect(screen.queryByText(question)).toBeNull();
      expect(window.location.pathname).toBe('/storage');
    });

    it('Save & Continue saves the move, then shows Insights', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      await moveSlider();
      clickInsights();
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      await waitFor(() => expect(window.location.pathname).toBe('/storage/insights'));
      expect(updateSpy).toHaveBeenCalledWith({ retention_days: 21 });
    });

    it('Back to Insights asks too, and stays on Overview until answered', async () => {
      await moveSlider();
      window.history.pushState(null, '', '/storage/insights');
      await act(async () => {
        window.dispatchEvent(new PopStateEvent('popstate'));
      });
      expect(await screen.findByText(question)).toBeInTheDocument();
      expect(window.location.pathname).toBe('/storage');
      expect(screen.getByRole('button', { name: 'Overview' })).toHaveAttribute('aria-current', 'page');
    });
  });

  it('opens on Insights when the page is loaded at its path', async () => {
    window.history.replaceState(null, '', '/storage/insights');
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(makeStorageInsights());
    render(<StoragePanel />);
    expect(await screen.findByRole('button', { name: 'Insights' })).toHaveAttribute('aria-current', 'page');
    window.history.replaceState(null, '', '/storage');
  });
});

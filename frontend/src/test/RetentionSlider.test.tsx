import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { RetentionSlider, sliderMarkLeft } from '../components/storage/RetentionSlider.tsx';
import { describeNextCleanup } from '../components/storage/PrunePreviewModal.tsx';
import { formatBytes } from '../utils/formatters.ts';
import * as systemApi from '../api/system.ts';
import { ApiError } from '../api/client.ts';
import { makePrunePreview } from './apiFixtures.ts';

describe('RetentionSlider Component', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders slider supporting default 30 days with presets [3, 7, 14, 30]', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    expect(screen.getByText('Log Retention Policy')).toBeInTheDocument();
    // Header and Preset button both display 14 Days
    expect(screen.getAllByText('14 Days').length).toBe(2);

    const slider = screen.getByRole('slider', { name: 'Retention period in days' }) as HTMLInputElement;
    expect(slider).toBeInTheDocument();
    expect(slider).toHaveAttribute('aria-valuetext', '14 days');
    // A scale marker is named by its visible text, and its title describes it
    const marker = screen.getByRole('button', { name: '14d' });
    expect(marker).toHaveAttribute('title', 'Set retention to 14 days');
    expect(slider.min).toBe('1');
    expect(slider.max).toBe('30');
    expect(slider.value).toBe('14');

    // Verify preset quick-select buttons exist
    const presets = [3, 7, 14, 30];
    presets.forEach((val) => {
      expect(screen.getByRole('button', { name: `${val} Days` })).toBeInTheDocument();
    });
  });

  it('supports custom maxRetentionDays with expanded presets and slider max', () => {
    render(
      <RetentionSlider
        retentionDays={30}
        maxRetentionDays={90}
        onSaveRetention={vi.fn()}
      />
    );

    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider.max).toBe('90');

    // Presets include higher presets up to 90
    const expectedPresets = [3, 7, 14, 30, 60, 90];
    expectedPresets.forEach((val) => {
      expect(screen.getByRole('button', { name: `${val} Days` })).toBeInTheDocument();
    });
  });

  it('places each tick under the middle of the slider thumb at its value', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    [3, 7, 14, 30].forEach((val) => {
      const tickContainer = screen.getByTitle(`Set retention to ${val} days`);
      expect(tickContainer.getAttribute('style')).toContain(sliderMarkLeft(val, 1, 30));
    });
  });

  it('updates selected days when clicking a preset button or dragging slider', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    // Click 7 Days preset
    const preset7Btn = screen.getByRole('button', { name: '7 Days' });
    fireEvent.click(preset7Btn);

    expect(screen.getAllByText('7 Days').length).toBe(2);
    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider.value).toBe('7');

    // Click tick for 30 days
    const tick30 = screen.getByTitle('Set retention to 30 days');
    fireEvent.click(tick30);

    expect(screen.getAllByText('30 Days').length).toBe(2);
    expect(slider.value).toBe('30');
  });

  it('disables save button when unchanged and enables it when modified', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(makePrunePreview({
      retention_days: 7, cutoff: '2026-09-20T12:00:00+00:00', logs: 0, history_alerts: 0, history_on_demand: 0,
      history_digests: 0, history_maintenance: 0, history_total: 0, metrics: 0, ai_audit: 0, total: 0,
    }));
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    const saveBtn = screen.getByRole('button', { name: /Save Retention Policy/i });
    expect(saveBtn).toBeDisabled();
    expect(saveBtn.className).toContain('disabled:opacity-50');

    // Change to 7 days
    const preset7Btn = screen.getByRole('button', { name: '7 Days' });
    fireEvent.click(preset7Btn);

    expect(saveBtn).not.toBeDisabled();
    expect(saveBtn.className).toContain('bg-accent-700');

    fireEvent.click(saveBtn);
    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(7);
    });

    await waitFor(() => {
      expect(screen.getByText('Saved!')).toBeInTheDocument();
    });
  });

  const emptyPreview = {
    retention_days: 14,
    cutoff: '2026-09-20T12:00:00+00:00',
    logs: 0,
    history_alerts: 0,
    history_on_demand: 0,
    history_digests: 0,
    history_maintenance: 0,
    history_total: 0,
    metrics: 0,
    ai_audit: 0,
    total: 0,
    last_cleanup_at: null,
    next_cleanup_at: null,
  };

  const dataPreview = {
    ...emptyPreview,
    retention_days: 7,
    logs: 1200,
    history_alerts: 3,
    history_on_demand: 2,
    history_digests: 1,
    history_maintenance: 4,
    history_total: 10,
    ai_audit: 2,
    total: 1212,
  };

  const pruneResult = {
    status: 'ok',
    deleted_logs: 120,
    deleted_metrics: 5,
    deleted_history: 7,
    deleted_ai_audit: 3,
    metrics: {
      recorded_at: '2026-09-04T12:00:00Z',
      db_size_bytes: 4096000,
      disk_free_bytes: 10000000,
      disk_total_bytes: 20000000,
      total_logs_count: 500,
    },
  };

  it('previews and then purges expired logs and history with the Purge button', async () => {
    const previewSpy = vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue({ ...dataPreview, retention_days: 14 });
    const pruneSpy = vi.spyOn(systemApi, 'triggerManualPrune').mockResolvedValue(pruneResult);

    const onPruneCompleted = vi.fn();
    render(
      <RetentionSlider
        retentionDays={14}
        onSaveRetention={vi.fn()}
        onPruneCompleted={onPruneCompleted}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: /Purge Expired Logs & History Now/i }));

    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledWith();
      expect(screen.getByTestId('prune-preview-list')).toBeInTheDocument();
    });
    // Nothing is purged until the user confirms
    expect(pruneSpy).not.toHaveBeenCalled();
    const list = screen.getByTestId('prune-preview-list');
    expect(list).toHaveTextContent('Logs');
    expect(list).toHaveTextContent('1,200');
    expect(list).toHaveTextContent('Maintenance windows');
    expect(list).toHaveTextContent('AI audit records');

    fireEvent.click(screen.getByRole('button', { name: /^Delete Now$/i }));

    await waitFor(() => {
      expect(pruneSpy).toHaveBeenCalled();
      expect(onPruneCompleted).toHaveBeenCalled();
      expect(screen.getByText('Prune Completed Successfully:')).toBeInTheDocument();
      expect(screen.getByText('120')).toBeInTheDocument();
      expect(screen.getByText('7')).toBeInTheDocument();
    });
  });

  it('shows nothing to purge and no confirm button when no data is expired', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(emptyPreview);
    const pruneSpy = vi.spyOn(systemApi, 'triggerManualPrune').mockResolvedValue(pruneResult);

    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Purge Expired Logs & History Now/i }));

    await waitFor(() => {
      expect(screen.getByText(/there is nothing to purge right now/i)).toBeInTheDocument();
    });
    expect(screen.queryByRole('button', { name: /Delete Now/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.queryByText(/there is nothing to purge right now/i)).not.toBeInTheDocument();
    expect(pruneSpy).not.toHaveBeenCalled();
  });

  it('shows the preview modal when lowering retention and cancel saves nothing', async () => {
    const previewSpy = vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(dataPreview);
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));

    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledWith(7);
      expect(screen.getByTestId('prune-preview-list')).toBeInTheDocument();
    });
    expect(screen.getByText(/Lowering retention to 7 days/i)).toBeInTheDocument();
    expect(onSaveMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    expect(onSaveMock).not.toHaveBeenCalled();
    expect((screen.getByRole('slider') as HTMLInputElement).value).toBe('14');
    expect(screen.queryByTestId('prune-preview-list')).not.toBeInTheDocument();
  });

  it('saves only when choosing to delete at the next daily cleanup', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue({
      ...dataPreview,
      next_cleanup_at: new Date(Date.now() + 5 * 3600 * 1000).toISOString(),
    });
    const pruneSpy = vi.spyOn(systemApi, 'triggerManualPrune').mockResolvedValue(pruneResult);
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));
    await waitFor(() => {
      expect(screen.getByText(/The next daily cleanup runs in about 5 hours/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Delete at Next Daily Cleanup/i }));

    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(7);
      expect(screen.getByText('Saved!')).toBeInTheDocument();
    });
    expect(pruneSpy).not.toHaveBeenCalled();
  });

  it('saves and then purges immediately when choosing Save and Delete Now', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(dataPreview);
    const order: string[] = [];
    const onSaveMock = vi.fn().mockImplementation(async () => {
      order.push('save');
    });
    vi.spyOn(systemApi, 'triggerManualPrune').mockImplementation(async () => {
      order.push('prune');
      return pruneResult;
    });
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Save and Delete Now/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Save and Delete Now/i }));

    await waitFor(() => {
      expect(screen.getByText('Prune Completed Successfully:')).toBeInTheDocument();
    });
    expect(order).toEqual(['save', 'prune']);
    expect(onSaveMock).toHaveBeenCalledWith(7);
  });

  it('saves without a modal when lowering retention would delete nothing', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(emptyPreview);
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));

    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(7);
    });
    expect(screen.queryByTestId('prune-preview-list')).not.toBeInTheDocument();
  });

  it('saves without a modal when only old metric samples would be deleted', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue({ ...emptyPreview, metrics: 5, total: 5 });
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));

    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(7);
    });
    expect(screen.queryByTestId('prune-preview-list')).not.toBeInTheDocument();
  });

  it('still shows the modal, listing metric samples, when logs would also be deleted', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue({ ...emptyPreview, logs: 3, metrics: 5, total: 8 });
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));

    await waitFor(() => {
      expect(screen.getByTestId('prune-preview-list')).toBeInTheDocument();
    });
    expect(onSaveMock).not.toHaveBeenCalled();
  });

  it('saves without checking a preview when raising retention', async () => {
    const previewSpy = vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(dataPreview);
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '30 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));

    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(30);
    });
    expect(previewSpy).not.toHaveBeenCalled();
  });

  it('does not save and shows an error when the preview cannot be loaded', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockRejectedValue(new Error('Preview unavailable'));
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));

    await waitFor(() => {
      expect(screen.getByText(/Preview unavailable/i)).toBeInTheDocument();
    });
    expect(onSaveMock).not.toHaveBeenCalled();
  });

  it('describes the next daily cleanup in plain terms', () => {
    const now = Date.parse('2026-10-14T12:00:00Z');
    expect(describeNextCleanup(null, now)).toBe('at the next startup or within 24 hours');
    expect(describeNextCleanup('2026-10-14T12:00:30Z', now)).toBe('within the next minute');
    expect(describeNextCleanup('2026-10-14T12:45:00Z', now)).toBe('in about 45 minutes');
    expect(describeNextCleanup('2026-10-14T17:10:00Z', now)).toBe('in about 5 hours');
  });


  it('renders explanatory caption and Info icon with tooltip about the cleanup schedule and day files', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    // Explanatory footnote caption
    expect(
      screen.getByText(
        'Old logs and history are automatically cleaned up daily. Purging deletes them immediately and frees space for new logs.'
      )
    ).toBeInTheDocument();

    // Info icon tooltip: 1.4.0 keeps logs in day files by received time, not in reused pages of one file
    const tooltip = screen.getByTitle(/one file per UTC day, by the time LogShed received them/i);
    expect(tooltip.getAttribute('title')).toContain('a few minutes after each midnight UTC');
    expect(tooltip.getAttribute('title')).not.toMatch(/reuses free database pages/i);
  });

  it('handles boundary condition maxRetentionDays=1 without NaN styles and formats singular 1 Day', () => {
    render(<RetentionSlider retentionDays={1} maxRetentionDays={1} onSaveRetention={vi.fn()} />);

    // Header displays 1 Day
    expect(screen.getAllByText('1 Day').length).toBe(2);

    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider.min).toBe('1');
    expect(slider.max).toBe('1');
    expect(slider.value).toBe('1');

    // Preset button displays singular 1 Day
    const presetBtn = screen.getByRole('button', { name: '1 Day' });
    expect(presetBtn).toBeInTheDocument();

    // Tick does not have NaN in left style
    const tick = screen.getByTitle('Set retention to 1 day');
    expect(tick).toBeInTheDocument();
    expect(tick.getAttribute('style')).toContain(sliderMarkLeft(1, 1, 1));
    expect(tick.getAttribute('style')).not.toContain('NaN');
  });

  it('clamps retentionDays state when prop exceeds maxRetentionDays', () => {
    render(<RetentionSlider retentionDays={30} maxRetentionDays={7} onSaveRetention={vi.fn()} />);

    // Header displays clamped 7 Days
    expect(screen.getAllByText('7 Days').length).toBe(2);

    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider.max).toBe('7');
    expect(slider.value).toBe('7');
  });

  it('supports Enter and Space keyboard navigation on step markers', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    const tick30 = screen.getByTitle('Set retention to 30 days');
    expect(tick30).toHaveAttribute('role', 'button');
    expect(tick30).toHaveAttribute('tabIndex', '0');

    // Press Enter on 30d tick
    fireEvent.keyDown(tick30, { key: 'Enter' });
    expect(screen.getAllByText('30 Days').length).toBe(2);

    // Press Space on 7d tick
    const tick7 = screen.getByTitle('Set retention to 7 days');
    fireEvent.keyDown(tick7, { key: ' ' });
    expect(screen.getAllByText('7 Days').length).toBe(2);
  });

  it('disables slider, presets, and save button with override badge when retentionOverridden is true', () => {
    const onSave = vi.fn();
    render(
      <RetentionSlider
        retentionDays={60}
        maxRetentionDays={60}
        retentionOverridden={true}
        onSaveRetention={onSave}
      />
    );

    // Shows override badge
    expect(
      screen.getByText('Locked by MAX_RETENTION_DAYS environment variable override (60 days)')
    ).toBeInTheDocument();

    // Since maxRetentionDays > 30, shows concise non-technical note
    expect(
      screen.getByText(
        'Extended retention (>30 days) requires additional disk storage and may increase search times over large log volumes.'
      )
    ).toBeInTheDocument();

    // Slider is disabled
    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider).toBeDisabled();

    // Presets are disabled
    const preset30Btn = screen.getByRole('button', { name: '30 Days' });
    expect(preset30Btn).toBeDisabled();

    // Save button is disabled
    const saveBtn = screen.getByRole('button', { name: /Save Retention Policy/i });
    expect(saveBtn).toBeDisabled();

    // Clicking tick marker does not change days
    const tick14 = screen.getByTitle('Set retention to 14 days');
    fireEvent.click(tick14);
    expect(slider.value).toBe('60');
  });

  it('omits extended retention note when overridden retention is 30 days or less', () => {
    render(
      <RetentionSlider
        retentionDays={14}
        maxRetentionDays={14}
        retentionOverridden={true}
        onSaveRetention={vi.fn()}
      />
    );

    expect(
      screen.queryByText(/Extended retention/i)
    ).toBeNull();
  });

  it('renders Compact Database button and opens confirmation modal with details', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    const compactBtn = screen.getByRole('button', { name: /Compact Database/i });
    expect(compactBtn).toBeInTheDocument();

    // Clicking Compact Database opens the modal
    fireEvent.click(compactBtn);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(
      screen.getByText('The database will be repacked to return unused space to the host filesystem.')
    ).toBeInTheDocument();
    expect(
      screen.getByText('SQLite database writes will pause briefly during compaction (incoming logs will buffer in memory).')
    ).toBeInTheDocument();
    expect(
      screen.getByText('Needs free disk space of about twice the current database size while it runs.')
    ).toBeInTheDocument();

    // Clicking Cancel closes modal without calling triggerVacuum
    const cancelBtn = screen.getByRole('button', { name: 'Cancel' });
    fireEvent.click(cancelBtn);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('executes vacuum on confirmation, shows progress, displays reclaimed space, and notifies callback', async () => {
    const onVacuumMock = vi.fn();
    const vacuumSpy = vi.spyOn(systemApi, 'triggerVacuum').mockImplementation(
      () =>
        new Promise((resolve) =>
          setTimeout(
            () =>
              resolve({
                status: 'ok',
                previous_size_bytes: 1400000000,
                new_size_bytes: 400000000,
                reclaimed_bytes: 1000000000,
                metrics: {
                  recorded_at: '2026-09-28T00:00:00Z',
                  db_size_bytes: 400000000,
                  disk_free_bytes: 50000000000,
                  disk_total_bytes: 100000000000,
                  total_logs_count: 5000,
                },
              }),
            50
          )
        )
    );

    render(
      <RetentionSlider
        retentionDays={14}
        onSaveRetention={vi.fn()}
        onVacuumCompleted={onVacuumMock}
      />
    );

    // Open modal
    const compactBtn = screen.getByRole('button', { name: /Compact Database/i });
    fireEvent.click(compactBtn);

    // Click Confirm button inside modal
    const confirmBtn = screen.getByRole('button', { name: /Confirm & Compact/i });
    fireEvent.click(confirmBtn);

    // Modal closes and active progress state is shown
    await waitFor(() => {
      expect(
        screen.getAllByText('Compacting database... Ingestion writes temporarily paused').length
      ).toBeGreaterThanOrEqual(1);
    });

    // Wait for completion
    await waitFor(() => {
      expect(vacuumSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByText('Database Compaction Completed Successfully:')).toBeInTheDocument();
    });

    expect(screen.getByText(formatBytes(1000000000))).toBeInTheDocument();
    expect(onVacuumMock).toHaveBeenCalledTimes(1);
  });

  it('displays error banner when compaction fails', async () => {
    vi.spyOn(systemApi, 'triggerVacuum').mockRejectedValue(
      new Error('Insufficient temporary disk headroom available for database compaction.')
    );

    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    // Open modal
    const compactBtn = screen.getByRole('button', { name: /Compact Database/i });
    fireEvent.click(compactBtn);

    // Confirm
    const confirmBtn = screen.getByRole('button', { name: /Confirm & Compact/i });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(
        screen.getByText('Insufficient temporary disk headroom available for database compaction.')
      ).toBeInTheDocument();
    });
  });

  it('says the retention was saved when Save and Delete Now saves but the purge is busy (409)', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(dataPreview);
    vi.spyOn(systemApi, 'triggerManualPrune').mockRejectedValue(new ApiError(409, 'Prune already running'));
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: /Save Retention Policy/i }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Save and Delete Now/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: /Save and Delete Now/i }));

    await waitFor(() => {
      expect(screen.getByText(/Retention saved\. Purge is busy, try again shortly/i)).toBeInTheDocument();
    });
    expect(onSaveMock).toHaveBeenCalledWith(7);
    expect(screen.queryByText(/Failed to update retention period/i)).not.toBeInTheDocument();
  });
});

describe('sliderMarkLeft', () => {
  it('puts a mark under the middle of the thumb: half a thumb in at each end, in proportion between', () => {
    const at = (fraction: number) => `calc(var(--range-thumb-size) / 2 + (100% - var(--range-thumb-size)) * ${fraction})`;
    expect(sliderMarkLeft(1, 1, 30)).toBe(at(0));
    expect(sliderMarkLeft(3, 1, 30)).toBe(at(2 / 29));
    expect(sliderMarkLeft(30, 1, 30)).toBe(at(1));
    expect(sliderMarkLeft(5, 5, 5)).toBe(at(0));
  });
});

import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { RetentionSlider, sliderMarkLeft } from '../components/storage/RetentionSlider.tsx';
import { describeNextCleanup } from '../components/storage/PrunePreviewModal.tsx';
import * as systemApi from '../api/system.ts';
import { ApiError } from '../api/client.ts';
import { makePrunePreview } from './apiFixtures.ts';
import { getByTooltip, helpText, tooltipOf } from './tooltipQueries.ts';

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
    expect(tooltipOf(marker)).toBe('Set retention to 14 days');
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
      const tickContainer = getByTooltip(document.body, `Set retention to ${val} days`);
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
    const tick30 = getByTooltip(document.body, 'Set retention to 30 days');
    fireEvent.click(tick30);

    expect(screen.getAllByText('30 Days').length).toBe(2);
    expect(slider.value).toBe('30');
  });

  it('shows Save and Discard only once the slider differs from the saved retention', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(makePrunePreview({
      retention_days: 7, cutoff: '2026-09-20T12:00:00+00:00', logs: 0, history_alerts: 0, history_on_demand: 0,
      history_digests: 0, history_maintenance: 0, history_total: 0, metrics: 0, ai_audit: 0, total: 0,
    }));
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    expect(screen.queryByRole('button', { name: 'Save Log Retention Policy' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Discard Log Retention Policy changes' })).toBeNull();

    // Change to 7 days
    const preset7Btn = screen.getByRole('button', { name: '7 Days' });
    fireEvent.click(preset7Btn);

    const saveBtn = screen.getByRole('button', { name: 'Save Log Retention Policy' });
    expect(saveBtn.className).toContain('bg-accent-700');
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument();

    fireEvent.click(saveBtn);
    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(7);
    });

    await waitFor(() => {
      expect(screen.getByText('Saved')).toBeInTheDocument();
    });
  });

  it('reports an unsaved slider and saves it through saveTriggerRef', async () => {
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    const onDirtyChange = vi.fn();
    const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
    render(
      <RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} onDirtyChange={onDirtyChange} saveTriggerRef={saveTriggerRef} />
    );
    expect(onDirtyChange).toHaveBeenLastCalledWith(false);

    // Raising the retention needs no preview, so the save goes through at once
    fireEvent.click(screen.getByRole('button', { name: '30 Days' }));
    expect(onDirtyChange).toHaveBeenLastCalledWith(true);
    let ok: boolean | undefined;
    await act(async () => {
      ok = await saveTriggerRef.current!();
    });
    expect(ok).toBe(true);
    expect(onSaveMock).toHaveBeenCalledWith(30);
  });

  it('resolves false through saveTriggerRef when a lower retention first needs its preview', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(makePrunePreview({
      retention_days: 7, cutoff: '2026-09-20T12:00:00+00:00', logs: 120, history_alerts: 0, history_on_demand: 0,
      history_digests: 0, history_maintenance: 0, history_total: 0, metrics: 0, ai_audit: 0, total: 120,
    }));
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    const saveTriggerRef = { current: null } as { current: (() => Promise<boolean>) | null };
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} saveTriggerRef={saveTriggerRef} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    let ok: boolean | undefined;
    await act(async () => {
      ok = await saveTriggerRef.current!();
    });
    expect(ok).toBe(false);
    expect(onSaveMock).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('Discard puts the slider back to the saved retention and saves nothing', () => {
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    expect(screen.getByRole('slider')).toHaveValue('7');
    fireEvent.click(screen.getByRole('button', { name: 'Discard Log Retention Policy changes' }));

    expect(screen.getByRole('slider')).toHaveValue('14');
    expect(screen.queryByRole('button', { name: 'Save Log Retention Policy' })).toBeNull();
    expect(onSaveMock).not.toHaveBeenCalled();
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

  it('does not render standalone Purge Expired or Compact Database buttons', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    expect(screen.queryByRole('button', { name: /Purge Expired Logs & History Now/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Compact Database/i })).not.toBeInTheDocument();
  });

  it('shows the preview modal when lowering retention and cancel saves nothing', async () => {
    const previewSpy = vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(dataPreview);
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));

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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));
    await waitFor(() => {
      expect(screen.getByText(/The next daily cleanup runs in about 5 hours/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Delete at Next Daily Cleanup/i }));

    await waitFor(() => {
      expect(onSaveMock).toHaveBeenCalledWith(7);
      expect(screen.getByText('Saved')).toBeInTheDocument();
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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));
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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));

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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));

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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));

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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));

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
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));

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


  it('explains the cleanup schedule and day files behind the card\'s help, not in visible text', () => {
    render(<RetentionSlider retentionDays={14} onSaveRetention={vi.fn()} />);

    // 1.4.0 keeps logs in day files by received time, not in reused pages of one file
    const help = helpText('Log Retention Policy');
    expect(help).toContain('a few minutes after each midnight UTC');
    expect(help).toMatch(/one file per UTC day, by the time LogShed received them/i);
    expect(help).toContain('delete it now or at the next cleanup');
    expect(help).not.toMatch(/reuses free database pages/i);
    expect(screen.queryByText(/cleaned up daily/)).toBeNull();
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
    const tick = getByTooltip(document.body, 'Set retention to 1 day');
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

    const tick30 = getByTooltip(document.body, 'Set retention to 30 days');
    expect(tick30).toHaveAttribute('role', 'button');
    expect(tick30).toHaveAttribute('tabIndex', '0');

    // Press Enter on 30d tick
    fireEvent.keyDown(tick30, { key: 'Enter' });
    expect(screen.getAllByText('30 Days').length).toBe(2);

    // Press Space on 7d tick
    const tick7 = getByTooltip(document.body, 'Set retention to 7 days');
    fireEvent.keyDown(tick7, { key: ' ' });
    expect(screen.getAllByText('7 Days').length).toBe(2);
  });

  it('disables slider, presets, and save button with the lock badge when MAX_RETENTION_DAYS sets retention', () => {
    const onSave = vi.fn();
    render(
      <RetentionSlider
        retentionDays={60}
        maxRetentionDays={60}
        retentionLockedBy="MAX_RETENTION_DAYS"
        onSaveRetention={onSave}
      />
    );

    // Shows override badge
    expect(screen.getByTestId('env-lock')).toHaveTextContent('Locked by MAX_RETENTION_DAYS');

    // Since maxRetentionDays > 30, shows concise non-technical note
    expect(
      screen.getByText(
        'Over 30 days needs more disk and can slow searches.'
      )
    ).toBeInTheDocument();

    // Slider is disabled
    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider).toBeDisabled();
    // The badge describes the slider, and the locked tick marks say they are disabled
    expect(slider).toHaveAccessibleDescription('Locked by MAX_RETENTION_DAYS');
    expect(getByTooltip(document.body, 'Set retention to 14 days')).toHaveAttribute('aria-disabled', 'true');

    // Presets are disabled
    const preset30Btn = screen.getByRole('button', { name: '30 Days' });
    expect(preset30Btn).toBeDisabled();

    // No Save button
    expect(screen.queryByRole('button', { name: 'Save Log Retention Policy' })).toBeNull();

    // Clicking tick marker does not change days
    const tick14 = getByTooltip(document.body, 'Set retention to 14 days');
    fireEvent.click(tick14);
    expect(slider.value).toBe('60');
  });

  it('omits extended retention note when overridden retention is 30 days or less', () => {
    render(
      <RetentionSlider
        retentionDays={14}
        maxRetentionDays={14}
        retentionLockedBy="MAX_RETENTION_DAYS"
        onSaveRetention={vi.fn()}
      />
    );

    expect(
      screen.queryByText(/Over 30 days/i)
    ).toBeNull();
  });

  it('says the retention was saved when Save and Delete Now saves but the purge is busy (409)', async () => {
    vi.spyOn(systemApi, 'fetchPrunePreview').mockResolvedValue(dataPreview);
    vi.spyOn(systemApi, 'triggerManualPrune').mockRejectedValue(new ApiError(409, 'Prune already running'));
    const onSaveMock = vi.fn().mockResolvedValue(undefined);
    render(<RetentionSlider retentionDays={14} onSaveRetention={onSaveMock} />);

    fireEvent.click(screen.getByRole('button', { name: '7 Days' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Log Retention Policy' }));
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

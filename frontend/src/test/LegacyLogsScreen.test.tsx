import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import * as authApi from '../api/auth.ts';
import * as backupsApi from '../api/backups.ts';
import * as systemApi from '../api/system.ts';
import { AuthProvider } from '../context/AuthContext.tsx';
import { LEGACY_POLL_MS, legacyProgressText } from '../components/recovery/LegacyLogsScreen.tsx';
import { StartupGate } from '../components/recovery/StartupGate.tsx';
import { HealthResponse } from '../types.ts';
import * as reloadModule from '../utils/reloadPage.ts';
import { makeLegacyLogsDetails, makeAuthStatus } from './apiFixtures.ts';

const GiB = 1024 ** 3;
const WAITING: HealthResponse = {
  status: 'legacy_logs',
  upgrade: { stage: 'choose', done: 0, total: 0, from_schema: 0, target_schema: 0, target_release: '2.0.0' },
};
const DETAILS = makeLegacyLogsDetails({
  status: 'legacy_logs',
  stage: 'choose',
  count: 1234567,
  oldest: '2026-03-03T10:00:00+00:00',
  newest: '2026-10-14T18:00:00+00:00',
  keep_needed_bytes: 2.1 * GiB,
  delete_needed_bytes: 0.5 * GiB,
  free_bytes: 715 * GiB,
  server_timezone: 'UTC',
});

/** The button, once the details have loaded (until then every choice is disabled). */
async function readyButton(name: string): Promise<HTMLElement> {
  const button = await screen.findByRole('button', { name });
  await waitFor(() => expect(button).toBeEnabled());
  return button;
}

function renderGate() {
  return render(
    <AuthProvider>
      <StartupGate>
        <div>The app</div>
      </StartupGate>
    </AuthProvider>
  );
}

describe('LegacyLogsScreen', () => {
  let reload: MockInstance<typeof reloadModule.reloadPage>;

  beforeEach(() => {
    vi.restoreAllMocks();
    reload = vi.spyOn(reloadModule, 'reloadPage').mockImplementation(() => {});
    vi.spyOn(authApi, 'getAuthStatus').mockResolvedValue(makeAuthStatus({ authenticated: true }));
    vi.spyOn(backupsApi, 'fetchLegacyLogs').mockResolvedValue(DETAILS);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('asks for sign-in first', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    vi.spyOn(authApi, 'getAuthStatus').mockResolvedValue(makeAuthStatus({ authenticated: false }));
    renderGate();
    expect(await screen.findByText(/Sign in to keep or delete them\. It is not receiving logs until then\./)).toBeInTheDocument();
    expect(backupsApi.fetchLegacyLogs).not.toHaveBeenCalled();
    expect(screen.queryByText('The app')).not.toBeInTheDocument();
  });

  it('shows the logs, the dates and the space Keep them needs', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    renderGate();
    expect(await screen.findByRole('heading', { name: 'Logs from before 1.4.0 need a decision' })).toBeInTheDocument();
    expect(
      await screen.findByText(
        'This database still holds 1,234,567 logs received before LogShed 1.4.0 (Mar 3, 2026 to Oct 14, 2026). LogShed 2.0.0 cannot read them where they are, so it waits here until you keep or delete them. It is not receiving logs until then.'
      )
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'Copies them into the daily log files LogShed uses now, then shrinks the database. Needs about 2.1 GB free; 715 GB is free. Logs sent through the HTTP ingest API are shown as syslog.'
      )
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Keep them' })).toBeEnabled();
    expect(screen.getByText('Recommended')).toBeInTheDocument();
    expect(
      screen.getByText('Removes these logs for good, then shrinks the database. Needs about 512 MB free; 715 GB is free.')
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Check again' })).not.toBeInTheDocument();
    expect(screen.queryByText(/already converted/)).not.toBeInTheDocument();
  });

  it('disables Keep them without the space, and Check again asks again', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    const fetch = vi.spyOn(backupsApi, 'fetchLegacyLogs').mockResolvedValue({ ...DETAILS, free_bytes: 1.4 * GiB });
    renderGate();
    expect(await screen.findByText('Needs about 2.1 GB free; 1.4 GB is free. Free some space, then press Check again.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Keep them' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Delete them' })).toBeEnabled();

    fetch.mockResolvedValueOnce(DETAILS);
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Keep them' })).toBeEnabled());
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it('disables Delete them too when even that has no room', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    vi.spyOn(backupsApi, 'fetchLegacyLogs').mockResolvedValue({ ...DETAILS, free_bytes: 0.25 * GiB });
    renderGate();
    expect(await screen.findByText('Needs about 512 MB free; 256 MB is free. Free some space, then press Check again.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Delete them' })).toBeDisabled();
    expect(screen.getAllByRole('button', { name: 'Check again' })).toHaveLength(1);
  });

  it('says how far a stopped conversion got, and why the last attempt stopped', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    vi.spyOn(backupsApi, 'fetchLegacyLogs').mockResolvedValue({ ...DETAILS, converted: 412000, error: 'database or disk is full' });
    renderGate();
    expect(await screen.findByText('412,000 of 1,234,567 already converted; Keep them continues from there.')).toBeInTheDocument();
    expect(screen.getByText('The last attempt stopped: database or disk is full')).toBeInTheDocument();
  });

  it('keeps them, follows the conversion and opens LogShed when it is ready', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const health = vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    const choose = vi.spyOn(backupsApi, 'chooseLegacyLogs').mockResolvedValue(undefined);
    renderGate();
    fireEvent.click(await readyButton('Keep them'));
    await waitFor(() => expect(choose).toHaveBeenCalledWith('convert'));
    expect(await screen.findByText('Converting logs from before 1.4.0: 0 of 1,234,567 (0%).')).toBeInTheDocument();
    expect(screen.getByText(/LogShed opens by itself when it is done\./)).toBeInTheDocument();

    health.mockResolvedValueOnce({ ...WAITING, upgrade: { ...WAITING.upgrade!, stage: 'converting', done: 412000, total: 1234567 } });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LEGACY_POLL_MS);
    });
    expect(screen.getByText('Converting logs from before 1.4.0: 412,000 of 1,234,567 (33%).')).toBeInTheDocument();

    health.mockResolvedValueOnce({ ...WAITING, upgrade: { ...WAITING.upgrade!, stage: 'shrinking' } });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LEGACY_POLL_MS);
    });
    expect(screen.getByText('Shrinking the database.')).toBeInTheDocument();
    expect(reload).not.toHaveBeenCalled();

    health.mockResolvedValueOnce({ status: 'ok' });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LEGACY_POLL_MS);
    });
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('comes back to the choice when the conversion stops', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const health = vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    vi.spyOn(backupsApi, 'chooseLegacyLogs').mockResolvedValue(undefined);
    renderGate();
    fireEvent.click(await readyButton('Keep them'));
    await screen.findByText(/Converting logs from before 1.4.0/);
    vi.spyOn(backupsApi, 'fetchLegacyLogs').mockResolvedValue({ ...DETAILS, converted: 5000, error: 'database or disk is full' });
    health.mockResolvedValueOnce(WAITING);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LEGACY_POLL_MS);
    });
    expect(await screen.findByText('The last attempt stopped: database or disk is full')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Keep them' })).toBeEnabled();
  });

  it('deletes them only after confirmation', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(WAITING);
    const choose = vi.spyOn(backupsApi, 'chooseLegacyLogs').mockResolvedValue(undefined);
    renderGate();
    fireEvent.click(await readyButton('Delete them'));
    const dialog = await screen.findByTestId('delete-legacy-dialog');
    expect(
      within(dialog).getByText(
        "Delete 1,234,567 logs from before 1.4.0? This cannot be undone, and LogShed's upgrade backups do not hold logs."
      )
    ).toBeInTheDocument();
    expect(within(dialog).getByText('To keep a copy, stop the container and copy the data folder first.')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(choose).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Delete them' }));
    fireEvent.click(within(await screen.findByTestId('delete-legacy-dialog')).getByRole('button', { name: 'Delete them' }));
    await waitFor(() => expect(choose).toHaveBeenCalledWith('delete'));
    expect(await screen.findByText('Deleting logs from before 1.4.0.')).toBeInTheDocument();
  });

  it('words each stage', () => {
    expect(legacyProgressText({ stage: 'converting', done: 1, total: 3, from_schema: 0, target_schema: 0 })).toBe(
      'Converting logs from before 1.4.0: 1 of 3 (33%).'
    );
    expect(legacyProgressText({ stage: 'starting', from_schema: 0, target_schema: 0 })).toBe('Starting LogShed.');
  });
});

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as backupsApi from '../api/backups.ts';
import * as settingsApi from '../api/settings.ts';
import {
  BACKUP_POLL_MS,
  DatabaseBackupsCard,
  SETTINGS_ONLY_NOTE,
  backupKindLabel,
  expiryLabel,
} from '../components/storage/DatabaseBackupsCard.tsx';
import { BackupItem, BackupJob } from '../types.ts';
import { makeBackupItem, makeBackupJob, makeBackupSchedule, makeSystemSettings } from './apiFixtures.ts';

const PRE: BackupItem = {
  filename: 'logshed-backup-pre-v3-to-v4-20261113T080000Z.tar.gz',
  kind: 'pre-migration',
  schema_version: 3,
  target_schema: 4,
  from_release: '1.3.x',
  release: '1.4.x',
  logs_included: false,
  size_bytes: 300 * 1024 * 1024,
  created_at: '2026-11-13T08:00:00+00:00',
  expires_at: '2026-12-13T08:00:00+00:00',
  days_until_expiry: 30,
};
const MANUAL: BackupItem = makeBackupItem({
  filename: 'logshed-backup-manual-1.4.0-20261101T120000Z.tar.gz',
  kind: 'manual',
  schema_version: null,
  target_schema: null,
  release: '1.4.0',
  logs_included: true,
  size_bytes: 10 * 1024 * 1024,
  created_at: '2026-11-01T12:00:00+00:00',
  expires_at: '2026-12-01T12:00:00+00:00',
  days_until_expiry: 1,
});
const IDLE: BackupJob = makeBackupJob({ state: 'idle', done: 0, total: 0 });

function renderCard(props: Partial<React.ComponentProps<typeof DatabaseBackupsCard>> = {}) {
  const onSave = vi.fn().mockResolvedValue(undefined);
  const onChanged = vi.fn();
  render(
    <DatabaseBackupsCard
      backupBeforeMigration
      backupBeforeMigrationOverridden={false}
      onSaveBackupBeforeMigration={onSave}
      onBackupsChanged={onChanged}
      {...props}
    />
  );
  return { onSave, onChanged };
}

describe('DatabaseBackupsCard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_provider: 'gemini',
      ai_model: 'm',
      retention_days: 14,
      server_timezone: 'UTC',
    }));
    vi.spyOn(backupsApi, 'fetchBackups').mockResolvedValue({ backups: [PRE, MANUAL], total_size_bytes: PRE.size_bytes + MANUAL.size_bytes });
    vi.spyOn(backupsApi, 'fetchBackupJob').mockResolvedValue(IDLE);
    vi.spyOn(backupsApi, 'fetchBackupSchedule').mockResolvedValue(makeBackupSchedule());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('lists each archive with its kind, size, time, expiry and a download link', async () => {
    renderCard();
    expect(await screen.findByText('2 backups, 310 MB')).toBeInTheDocument();
    const list = screen.getByRole('list', { name: 'Database backups' });
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText('Before upgrade from 1.3.x to 1.4.x')).toBeInTheDocument();
    expect(within(rows[0]).getByText(/2026-11-13 08:00, 300 MB, expires in 30 days/)).toBeInTheDocument();
    expect(within(rows[1]).getByText('Manual, LogShed 1.4.0')).toBeInTheDocument();
    expect(within(rows[1]).getByText(/expires in 1 day$/)).toBeInTheDocument();
    // The backup before the 1.4 upgrade holds no logs: its small size is not a failure
    expect(within(rows[0]).getByText('Settings only, no logs')).toBeInTheDocument();
    expect(within(rows[0]).getByText(SETTINGS_ONLY_NOTE)).toBeInTheDocument();
    expect(within(rows[1]).queryByText('Settings only, no logs')).not.toBeInTheDocument();
    expect(within(rows[1]).queryByText(SETTINGS_ONLY_NOTE)).not.toBeInTheDocument();
    const link = within(rows[0]).getByRole('link', { name: `Download ${PRE.filename}` });
    expect(link).toHaveAttribute('href', `/api/system/backups/${PRE.filename}/download`);
    expect(link).toHaveAttribute('download', PRE.filename);
  });

  it('says when there are no backups', async () => {
    vi.spyOn(backupsApi, 'fetchBackups').mockResolvedValue({ backups: [], total_size_bytes: 0 });
    renderCard();
    expect(await screen.findByText('No backups yet.')).toBeInTheDocument();
    expect(screen.getByText('none')).toBeInTheDocument();
  });

  it('saves the toggle', async () => {
    const { onSave } = renderCard();
    const box = await screen.findByRole('checkbox', { name: 'Back up the database before upgrades' });
    expect(box).toBeChecked();
    fireEvent.click(box);
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(false));
  });

  it('locks the toggle when the environment variable is set', async () => {
    renderCard({ backupBeforeMigrationOverridden: true });
    const box = await screen.findByRole('checkbox', { name: 'Back up the database before upgrades' });
    expect(box).toBeDisabled();
    // The notice is in the normal font; only the variable name is monospace
    const variable = screen.getByText('AUTO_BACKUP_ON_MIGRATION');
    expect(variable).toHaveClass('font-mono');
    expect(variable.parentElement).toHaveTextContent('Locked by the AUTO_BACKUP_ON_MIGRATION environment variable');
    expect(variable.parentElement!.closest('.font-mono')).toBeNull();
  });

  it('creates a backup, shows its progress and lists it when done', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fresh = { ...MANUAL, filename: 'logshed-backup-manual-1.4.0-20261113T090000Z.tar.gz', days_until_expiry: 30 };
    const create = vi.spyOn(backupsApi, 'createBackup').mockResolvedValue(makeBackupJob({ state: 'running', stage: 'copying', done: 0, total: 0 }));
    const job = vi.spyOn(backupsApi, 'fetchBackupJob');
    const { onChanged } = renderCard();
    await screen.findByText('2 backups, 310 MB');

    fireEvent.click(screen.getByRole('button', { name: 'Create backup now' }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Copying the database...')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Backing up...' })).toBeDisabled();

    job.mockResolvedValueOnce(makeBackupJob({ state: 'running', stage: 'compressing', done: 50 * 1024 * 1024, total: 200 * 1024 * 1024 }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(BACKUP_POLL_MS);
    });
    expect(screen.getByText('Compressing: 50 MB of 200 MB (25%)')).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: 'Backup progress' })).toHaveAttribute('aria-valuenow', '25');

    job.mockResolvedValueOnce(makeBackupJob({ state: 'done', done: 0, total: 0, filename: fresh.filename, size_bytes: 12 * 1024 * 1024 }));
    vi.spyOn(backupsApi, 'fetchBackups').mockResolvedValue({ backups: [fresh, PRE, MANUAL], total_size_bytes: 322 * 1024 * 1024 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(BACKUP_POLL_MS);
    });
    expect(screen.getByText(`Backup written: ${fresh.filename} (12 MB).`)).toBeInTheDocument();
    expect(screen.getByText('3 backups, 322 MB')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create backup now' })).toBeEnabled();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('shows why a backup could not start', async () => {
    vi.spyOn(backupsApi, 'createBackup').mockRejectedValue(new Error('Not enough free space for a database backup'));
    renderCard();
    await screen.findByText('2 backups, 310 MB');
    fireEvent.click(screen.getByRole('button', { name: 'Create backup now' }));
    expect(await screen.findByText('Not enough free space for a database backup')).toBeInTheDocument();
  });

  it('shows a backup that failed while running', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.spyOn(backupsApi, 'fetchBackupJob')
      .mockResolvedValueOnce(makeBackupJob({ state: 'running', stage: 'copying', done: 0, total: 0 }))
      .mockResolvedValue(makeBackupJob({ state: 'failed', done: 0, total: 0, error: 'The backup failed: disk I/O error' }));
    renderCard();
    expect(await screen.findByText('Copying the database...')).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(BACKUP_POLL_MS);
    });
    expect(screen.getByText('The backup failed: disk I/O error')).toBeInTheDocument();
  });

  it('deletes an archive after confirmation', async () => {
    const remove = vi.spyOn(backupsApi, 'deleteBackup').mockResolvedValue(undefined);
    const { onChanged } = renderCard();
    await screen.findByText('2 backups, 310 MB');

    fireEvent.click(screen.getByRole('button', { name: `Delete ${MANUAL.filename}` }));
    const dialog = await screen.findByTestId('delete-backup-dialog');
    expect(within(dialog).getByText(MANUAL.filename)).toBeInTheDocument();
    expect(within(dialog).queryByText(/Settings only/)).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByTestId('delete-backup-dialog')).not.toBeInTheDocument());
    expect(remove).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: `Delete ${PRE.filename}` }));
    const settingsOnly = await screen.findByTestId('delete-backup-dialog');
    expect(within(settingsOnly).getByText(`Settings only, no logs. ${SETTINGS_ONLY_NOTE}`)).toBeInTheDocument();
    fireEvent.click(within(settingsOnly).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByTestId('delete-backup-dialog')).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: `Delete ${MANUAL.filename}` }));
    vi.spyOn(backupsApi, 'fetchBackups').mockResolvedValue({ backups: [PRE], total_size_bytes: PRE.size_bytes });
    fireEvent.click(within(await screen.findByTestId('delete-backup-dialog')).getByRole('button', { name: 'Delete backup' }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(MANUAL.filename));
    expect(await screen.findByText('1 backup, 300 MB')).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('words kinds and expiry', () => {
    expect(backupKindLabel(PRE)).toBe('Before upgrade from 1.3.x to 1.4.x');
    expect(backupKindLabel(MANUAL)).toBe('Manual, LogShed 1.4.0');
    const newUpgrade = { ...PRE, schema_version: null, target_schema: null, from_release: '1.3.x', release: '1.4.0-beta.1' };
    expect(backupKindLabel(newUpgrade)).toBe('Before upgrade from 1.3.x to 1.4.0-beta.1');
    // A schema the server names no release for keeps its number
    expect(backupKindLabel({ ...PRE, schema_version: 9, target_schema: 10, from_release: null, release: null })).toBe(
      'Before upgrade from schema 9 to schema 10'
    );
    expect(backupKindLabel({ ...MANUAL, schema_version: 9, release: null })).toBe('Manual, schema 9');
    expect(backupKindLabel({ ...MANUAL, kind: 'scheduled', release: '1.5.0' })).toBe('Scheduled, LogShed 1.5.0');
    expect(expiryLabel(0)).toBe('Expires today');
    expect(expiryLabel(1)).toBe('Expires in 1 day');
    expect(expiryLabel(12)).toBe('Expires in 12 days');
  });

  it('lists scheduled archives as kept by schedule and marks settings-only ones', async () => {
    const scheduled = makeBackupItem({
      filename: 'logshed-backup-scheduled-1.5.0-settings-20261203T030000Z.tar.gz',
      kind: 'scheduled',
      release: '1.5.0',
      logs_included: false,
      size_bytes: 512 * 1024,
      created_at: '2026-12-03T03:00:00+00:00',
      expires_at: null,
      days_until_expiry: null,
    });
    vi.spyOn(backupsApi, 'fetchBackups').mockResolvedValue({ backups: [scheduled], total_size_bytes: scheduled.size_bytes });
    renderCard();
    const list = await screen.findByRole('list', { name: 'Database backups' });
    expect(within(list).getByText('Scheduled, LogShed 1.5.0')).toBeInTheDocument();
    expect(within(list).getByText(/kept by schedule/)).toBeInTheDocument();
    expect(within(list).getByText('Settings only, no logs')).toBeInTheDocument();
  });

  it('configures and saves scheduled backups with opt-in logs and shows last run outcome', async () => {
    const saveSpy = vi.spyOn(backupsApi, 'updateBackupSchedule').mockResolvedValue(
      makeBackupSchedule({
        enabled: true,
        frequency: 'weekly',
        day_of_week: 0,
        schedule_time: '04:15',
        keep_count: 6,
        include_logs: true,
        last_run: '2026-12-03T04:15:00+00:00',
        last_status: 'ok',
        last_filename: 'logshed-backup-scheduled-1.5.0-20261203T041500Z.tar.gz',
      })
    );
    renderCard();
    await screen.findByText('2 backups, 310 MB');

    const enableBox = screen.getByRole('checkbox', { name: 'Scheduled backups' });
    expect(enableBox).not.toBeChecked();
    fireEvent.click(enableBox);

    const includeLogsBox = screen.getByRole('checkbox', { name: 'Include stored logs in scheduled backups' });
    expect(includeLogsBox).not.toBeChecked();
    fireEvent.click(includeLogsBox);

    const timeInput = screen.getByLabelText(/Time/);
    expect(timeInput).toHaveAttribute('type', 'time');
    fireEvent.change(timeInput, { target: { value: '04:15' } });
    fireEvent.change(screen.getByLabelText('Keep last'), { target: { value: '6' } });

    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));

    await waitFor(() =>
      expect(saveSpy).toHaveBeenCalledWith({
        enabled: true,
        frequency: 'weekly',
        day_of_week: 0,
        schedule_time: '04:15',
        keep_count: 6,
        include_logs: true,
      })
    );
    expect(await screen.findByText('Backup schedule saved.')).toBeInTheDocument();
    expect(screen.getByText(/Last scheduled backup:/)).toBeInTheDocument();
  });

  it('does not promise a next run for a failure when the schedule is off', async () => {
    vi.spyOn(backupsApi, 'fetchBackupSchedule').mockResolvedValue(
      makeBackupSchedule({
        enabled: false,
        last_run: '2026-12-03T03:00:00+00:00',
        last_status: 'failed',
        last_error: 'Not enough free space',
      })
    );
    renderCard();

    expect(await screen.findByText(/Last scheduled backup failed.*Not enough free space\./)).toBeInTheDocument();
    expect(screen.queryByText(/The next one runs/)).not.toBeInTheDocument();
  });

  it('shows last scheduled backup failure and allows disabling even with invalid draft time', async () => {
    vi.spyOn(backupsApi, 'fetchBackupSchedule').mockResolvedValue(
      makeBackupSchedule({
        enabled: true,
        last_run: '2026-12-03T03:00:00+00:00',
        last_status: 'failed',
        last_error: 'Not enough free space',
      })
    );
    const saveSpy = vi.spyOn(backupsApi, 'updateBackupSchedule').mockResolvedValue(makeBackupSchedule({ enabled: false }));
    renderCard();

    expect(
      await screen.findByText(/Last scheduled backup failed.*Not enough free space.*\. The next one runs at the next scheduled time\./),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Time/), { target: { value: '' } });
    expect(screen.getByText('Choose a time.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save schedule' })).toBeDisabled();

    // Unchecking Scheduled backups still lets the user save turning it off
    fireEvent.click(screen.getByRole('checkbox', { name: 'Scheduled backups' }));
    const saveBtn = screen.getByRole('button', { name: 'Save schedule' });
    expect(saveBtn).toBeEnabled();
    fireEvent.click(saveBtn);

    await waitFor(() =>
      expect(saveSpy).toHaveBeenCalledWith(expect.objectContaining({ enabled: false, schedule_time: '03:00' }))
    );
  });

  it('hides Day of week when switching to Daily and shows an error alert when saving fails', async () => {
    const saveSpy = vi
      .spyOn(backupsApi, 'updateBackupSchedule')
      .mockRejectedValueOnce(new Error('Database busy'))
      .mockResolvedValueOnce(makeBackupSchedule({ enabled: true, frequency: 'daily' }));
    renderCard();
    await screen.findByText('2 backups, 310 MB');

    fireEvent.click(screen.getByRole('checkbox', { name: 'Scheduled backups' }));
    expect(screen.getByRole('button', { name: /Day of week/i })).toBeInTheDocument();

    // Switch Frequency dropdown to Daily
    fireEvent.click(screen.getByRole('button', { name: /Frequency/i }));
    fireEvent.click(screen.getByRole('option', { name: 'Daily' }));
    expect(screen.queryByRole('button', { name: /Day of week/i })).not.toBeInTheDocument();

    // First save fails: alert shown
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Database busy');

    // Second save succeeds with frequency daily
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
    await waitFor(() =>
      expect(saveSpy).toHaveBeenLastCalledWith(expect.objectContaining({ enabled: true, frequency: 'daily' }))
    );
  });
});

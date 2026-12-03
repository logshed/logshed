import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertCircle, Archive, Check, Download, Lock, Plus, RefreshCw, Save, Trash2 } from 'lucide-react';
import {
  backupDownloadUrl,
  createBackup,
  deleteBackup,
  fetchBackupJob,
  fetchBackupSchedule,
  fetchBackups,
  updateBackupSchedule,
} from '../../api/backups.ts';
import { BackupItem, BackupJob, BackupSchedule } from '../../types.ts';
import { formatBytes, formatLocalTimestamp } from '../../utils/formatters.ts';
import { useServerTimezone } from '../../utils/hooks.ts';
import { Badge } from '../common/Badge.tsx';
import { Button, buttonClass, IconButton } from '../common/Button.tsx';
import { Card, CardHeader } from '../common/Card.tsx';
import { ConfirmDialog } from '../common/ConfirmDialog.tsx';
import { Checkbox, Field, SELECT_FIELD_CLASS, TextField } from '../common/Field.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';

/** How often the card asks for a running backup's progress. */
export const BACKUP_POLL_MS = 1000;

interface DatabaseBackupsCardProps {
  backupBeforeMigration: boolean;
  backupBeforeMigrationOverridden: boolean;
  onSaveBackupBeforeMigration: (value: boolean) => Promise<void>;
  /** After a backup is made or deleted (the Storage figures change). */
  onBackupsChanged?: () => void;
}

const FREQUENCY_OPTIONS: SelectOption[] = [
  { value: 'weekly', label: 'Weekly' },
  { value: 'daily', label: 'Daily' },
];

const DAY_OF_WEEK_OPTIONS: SelectOption[] = [
  { value: '0', label: 'Sunday' },
  { value: '1', label: 'Monday' },
  { value: '2', label: 'Tuesday' },
  { value: '3', label: 'Wednesday' },
  { value: '4', label: 'Thursday' },
  { value: '5', label: 'Friday' },
  { value: '6', label: 'Saturday' },
];

const DEFAULT_SCHEDULE: BackupSchedule = {
  enabled: false,
  frequency: 'weekly',
  day_of_week: 0,
  schedule_time: '03:00',
  keep_count: 4,
  include_logs: false,
  last_run: null,
  last_status: null,
  last_error: null,
  last_filename: null,
};

const TIME_PATTERN = /^([01]\d|2[0-3]):([0-5]\d)$/;

export function backupKindLabel(item: BackupItem): string {
  if (item.kind === 'pre-migration') {
    const from = item.from_release ?? `schema ${item.schema_version}`;
    const to = item.release ?? `schema ${item.target_schema}`;
    return `Before upgrade from ${from} to ${to}`;
  }
  if (item.kind === 'scheduled') {
    return `Scheduled, ${item.release ? `LogShed ${item.release}` : `schema ${item.schema_version}`}`;
  }
  return `Manual, ${item.release ? `LogShed ${item.release}` : `schema ${item.schema_version}`}`;
}

/** What a backup without the logs brings back (the backup before an upgrade that leaves the logs as they are). */
export const SETTINGS_ONLY_NOTE = 'A restore brings back the settings, rules and history, but no logs.';

export function expiryLabel(days: number): string {
  if (days <= 0) return 'Expires today';
  return days === 1 ? 'Expires in 1 day' : `Expires in ${days} days`;
}

function countLabel(count: number, bytes: number): string {
  if (count === 0) return 'none';
  return `${count} ${count === 1 ? 'backup' : 'backups'}, ${formatBytes(bytes)}`;
}

export const DatabaseBackupsCard: React.FC<DatabaseBackupsCardProps> = ({
  backupBeforeMigration,
  backupBeforeMigrationOverridden,
  onSaveBackupBeforeMigration,
  onBackupsChanged,
}) => {
  const serverTimezone = useServerTimezone();
  const [backups, setBackups] = useState<BackupItem[]>([]);
  const [totalBytes, setTotalBytes] = useState<number>(0);
  const [loaded, setLoaded] = useState<boolean>(false);
  const [job, setJob] = useState<BackupJob | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [isStarting, setIsStarting] = useState<boolean>(false);
  const [isSavingToggle, setIsSavingToggle] = useState<boolean>(false);
  const [toDelete, setToDelete] = useState<BackupItem | null>(null);
  const [isDeleting, setIsDeleting] = useState<boolean>(false);
  const [savedSchedule, setSavedSchedule] = useState<BackupSchedule>(DEFAULT_SCHEDULE);
  const [schedEnabled, setSchedEnabled] = useState<boolean>(false);
  const [schedFrequency, setSchedFrequency] = useState<'daily' | 'weekly'>('weekly');
  const [schedDayOfWeek, setSchedDayOfWeek] = useState<number>(0);
  const [schedTime, setSchedTime] = useState<string>('03:00');
  const [schedKeepCount, setSchedKeepCount] = useState<string>('4');
  const [schedIncludeLogs, setSchedIncludeLogs] = useState<boolean>(false);
  const [isSavingSchedule, setIsSavingSchedule] = useState<boolean>(false);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const [scheduleNotice, setScheduleNotice] = useState<string | null>(null);
  const onChangedRef = useRef(onBackupsChanged);
  useEffect(() => {
    onChangedRef.current = onBackupsChanged;
  });

  const loadList = useCallback(async () => {
    try {
      const list = await fetchBackups();
      setBackups(list.backups);
      setTotalBytes(list.total_size_bytes);
      setLoaded(true);
    } catch (err: any) {
      setErrorMsg(err.message || 'Could not load the list of backups.');
    }
  }, []);

  const applySchedule = useCallback((sched: BackupSchedule) => {
    setSavedSchedule(sched);
    setSchedEnabled(sched.enabled);
    setSchedFrequency(sched.frequency);
    setSchedDayOfWeek(sched.day_of_week);
    setSchedTime(sched.schedule_time);
    setSchedKeepCount(String(sched.keep_count));
    setSchedIncludeLogs(sched.include_logs);
  }, []);

  useEffect(() => {
    loadList();
    // A backup started before this page was opened is still followed
    fetchBackupJob()
      .then((current) => {
        if (current.state === 'running') setJob(current);
      })
      .catch(() => {});
    fetchBackupSchedule()
      .then(applySchedule)
      .catch(() => {});
  }, [loadList, applySchedule]);

  const running = job?.state === 'running';

  useEffect(() => {
    if (!running) return;
    const timer = setInterval(async () => {
      try {
        const current = await fetchBackupJob();
        if (current.state === 'running') {
          setJob(current);
          return;
        }
        setJob(null);
        if (current.state === 'done') {
          setNotice(`Backup written: ${current.filename} (${formatBytes(current.size_bytes ?? 0)}).`);
        } else if (current.state === 'failed') {
          setErrorMsg(current.error || 'The backup failed.');
        }
        await loadList();
        onChangedRef.current?.();
      } catch (err: any) {
        setJob(null);
        setErrorMsg(err.message || 'Lost track of the running backup.');
      }
    }, BACKUP_POLL_MS);
    return () => clearInterval(timer);
  }, [running, loadList]);

  const handleCreate = async () => {
    setErrorMsg(null);
    setNotice(null);
    setIsStarting(true);
    try {
      setJob(await createBackup());
    } catch (err: any) {
      setErrorMsg(err.message || 'Could not start the backup.');
    } finally {
      setIsStarting(false);
    }
  };

  const handleToggle = async (value: boolean) => {
    setErrorMsg(null);
    setIsSavingToggle(true);
    try {
      await onSaveBackupBeforeMigration(value);
    } catch (err: any) {
      setErrorMsg(err.message || 'Could not save the setting.');
    } finally {
      setIsSavingToggle(false);
    }
  };

  const handleDelete = async () => {
    if (!toDelete) return;
    setIsDeleting(true);
    setErrorMsg(null);
    setNotice(null);
    try {
      await deleteBackup(toDelete.filename);
      setToDelete(null);
      await loadList();
      onChangedRef.current?.();
    } catch (err: any) {
      setToDelete(null);
      setErrorMsg(err.message || 'Could not delete the backup.');
    } finally {
      setIsDeleting(false);
    }
  };

  const parsedKeepCount = Number(schedKeepCount);
  const keepCountError =
    !Number.isInteger(parsedKeepCount) || parsedKeepCount < 1 || parsedKeepCount > 30
      ? 'Enter a whole number between 1 and 30.'
      : null;
  const timeError = TIME_PATTERN.test(schedTime.trim())
    ? null
    : 'Enter a valid 24-hour time, e.g. 03:00 or 23:30.';
  const scheduleDirty =
    schedEnabled !== savedSchedule.enabled ||
    schedFrequency !== savedSchedule.frequency ||
    schedDayOfWeek !== savedSchedule.day_of_week ||
    schedTime.trim() !== savedSchedule.schedule_time ||
    parsedKeepCount !== savedSchedule.keep_count ||
    schedIncludeLogs !== savedSchedule.include_logs;

  const hasValidationError = schedEnabled && (Boolean(timeError) || Boolean(keepCountError));

  const handleSaveSchedule = async () => {
    if (hasValidationError) return;
    setScheduleError(null);
    setScheduleNotice(null);
    setIsSavingSchedule(true);
    try {
      const updated = await updateBackupSchedule({
        enabled: schedEnabled,
        frequency: schedFrequency,
        day_of_week: schedDayOfWeek,
        schedule_time: timeError ? savedSchedule.schedule_time : schedTime.trim(),
        keep_count: keepCountError ? savedSchedule.keep_count : parsedKeepCount,
        include_logs: schedIncludeLogs,
      });
      applySchedule(updated);
      setScheduleNotice(updated.enabled ? 'Backup schedule saved.' : 'Scheduled backups turned off.');
    } catch (err: any) {
      setScheduleError(err?.message || 'Could not save the backup schedule.');
    } finally {
      setIsSavingSchedule(false);
    }
  };

  const percent = job && job.total > 0 ? Math.min(100, Math.floor((job.done * 100) / job.total)) : null;
  const progressText =
    job?.stage === 'compressing' && job.total > 0
      ? `Compressing: ${formatBytes(job.done)} of ${formatBytes(job.total)} (${percent}%)`
      : 'Copying the database...';

  return (
    <Card data-testid="database-backups-card">
      <CardHeader
        title={
          <span className="inline-flex flex-wrap items-center gap-2">
            Database Backups
            {loaded && <Badge code>{countLabel(backups.length, totalBytes)}</Badge>}
          </span>
        }
        icon={<Archive />}
        description="Archives in the backups folder beside the database. Manual and pre-upgrade backups are deleted after 30 days; scheduled backups keep the last N."
        actions={
          <Button
            variant="primary"
            size="sm"
            onClick={handleCreate}
            disabled={running || isStarting}
            icon={running || isStarting ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
          >
            {running ? 'Backing up...' : 'Create backup now'}
          </Button>
        }
      />

      <div className="space-y-1.5">
        <Checkbox
          label="Back up the database before upgrades"
          checked={backupBeforeMigration}
          disabled={backupBeforeMigrationOverridden || isSavingToggle}
          onChange={(e) => handleToggle(e.target.checked)}
        />
        <p className="text-[11px] text-fg-muted leading-relaxed">
          Recommended. Before a new version changes the database, LogShed saves a copy here, and stops the upgrade if
          there is no room for it. Logging carries on while you create a backup by hand.
        </p>
        {backupBeforeMigrationOverridden && (
          <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-warning-500/10 border border-warning-500/20 text-[11px] font-mono text-warning-300">
            <Lock className="w-3.5 h-3.5 text-warning-400 shrink-0" />
            <span>Locked by the AUTO_BACKUP_ON_MIGRATION environment variable</span>
          </div>
        )}
      </div>

      {/* Scheduled Backups Configuration */}
      <div className="p-3.5 bg-canvas/60 rounded-lg border border-line-subtle space-y-3" data-testid="scheduled-backups-section">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="space-y-1">
            <Checkbox
              label="Scheduled backups"
              checked={schedEnabled}
              disabled={isSavingSchedule}
              onChange={(e) => {
                setSchedEnabled(e.target.checked);
                setScheduleNotice(null);
                setScheduleError(null);
              }}
            />
            <p className="text-[11px] text-fg-muted leading-relaxed">
              Automatically back up settings, rules and history on a schedule (off by default).
            </p>
          </div>
          {(schedEnabled || scheduleDirty) && (
            <Button
              variant="primary"
              size="sm"
              onClick={handleSaveSchedule}
              disabled={!scheduleDirty || isSavingSchedule || hasValidationError}
              icon={<Save className="w-3.5 h-3.5" />}
            >
              {isSavingSchedule ? 'Saving...' : 'Save schedule'}
            </Button>
          )}
        </div>

        {schedEnabled && (
          <div className="space-y-3 pt-1">
            <div className={`grid grid-cols-1 gap-3 ${schedFrequency === 'weekly' ? 'sm:grid-cols-4' : 'sm:grid-cols-3'}`}>
              <Field label="Frequency" id="backup-schedule-frequency" className="min-w-0">
                {({ id, labelId }) => (
                  <SelectDropdown
                    variant="panel"
                    fieldClassName={SELECT_FIELD_CLASS}
                    id={id}
                    labelledBy={labelId}
                    label="Frequency"
                    options={FREQUENCY_OPTIONS}
                    value={schedFrequency}
                    disabled={isSavingSchedule}
                    onChange={(v) => {
                      setSchedFrequency(v === 'daily' ? 'daily' : 'weekly');
                      setScheduleNotice(null);
                    }}
                  />
                )}
              </Field>

              {schedFrequency === 'weekly' && (
                <Field label="Day of week" id="backup-schedule-day" className="min-w-0">
                  {({ id, labelId }) => (
                    <SelectDropdown
                      variant="panel"
                      fieldClassName={SELECT_FIELD_CLASS}
                      id={id}
                      labelledBy={labelId}
                      label="Day of week"
                      options={DAY_OF_WEEK_OPTIONS}
                      value={String(schedDayOfWeek)}
                      disabled={isSavingSchedule}
                      onChange={(v) => {
                        setSchedDayOfWeek(Number(v));
                        setScheduleNotice(null);
                      }}
                    />
                  )}
                </Field>
              )}

              <TextField
                label={
                  <>
                    Time <span className="font-mono">({serverTimezone || 'server time'})</span>
                  </>
                }
                id="backup-schedule-time"
                mono
                type="text"
                value={schedTime}
                placeholder="03:00"
                maxLength={5}
                disabled={isSavingSchedule}
                error={timeError}
                hint="24-hour format (e.g. 03:00)."
                onChange={(e) => {
                  setSchedTime(e.target.value);
                  setScheduleNotice(null);
                }}
              />

              <TextField
                label="Keep last"
                id="backup-schedule-keep"
                mono
                type="number"
                min={1}
                max={30}
                value={schedKeepCount}
                disabled={isSavingSchedule}
                error={keepCountError}
                hint="Scheduled archives (1-30)."
                onChange={(e) => {
                  setSchedKeepCount(e.target.value);
                  setScheduleNotice(null);
                }}
              />
            </div>

            <div className="space-y-1">
              <Checkbox
                label="Include stored logs in scheduled backups"
                checked={schedIncludeLogs}
                disabled={isSavingSchedule}
                onChange={(e) => {
                  setSchedIncludeLogs(e.target.checked);
                  setScheduleNotice(null);
                }}
              />
              <p className="text-[11px] text-fg-muted leading-relaxed">
                Off by default: backs up settings, rules and history only (small and fast). Turn on to archive every day
                file of logs too; on large log stores this uses significant disk space and SSD writes on each run.
                LogShed still checks the free-space floor before writing.
              </p>
            </div>
          </div>
        )}

        {scheduleNotice && (
          <div className="p-2.5 bg-success-950/40 border border-success-800/60 rounded-sm flex items-start gap-2 text-xs text-success-300">
            <Check className="w-3.5 h-3.5 text-success-400 shrink-0 mt-0.5" />
            <span>{scheduleNotice}</span>
          </div>
        )}
        {scheduleError && (
          <div role="alert" className="p-2.5 bg-danger-950/60 border border-danger-800 rounded-sm flex items-start gap-2 text-xs text-danger-300">
            <AlertCircle className="w-3.5 h-3.5 text-danger-400 shrink-0 mt-0.5" />
            <span>{scheduleError}</span>
          </div>
        )}

        {savedSchedule.last_run && savedSchedule.last_status === 'ok' && (
          <p className="text-[11px] text-fg-muted font-mono">
            Last scheduled backup: {formatLocalTimestamp(savedSchedule.last_run, true, serverTimezone)}
            {savedSchedule.last_filename ? ` (${savedSchedule.last_filename})` : ''}
          </p>
        )}
        {savedSchedule.last_run && savedSchedule.last_status === 'failed' && (
          <div className="p-2.5 bg-warning-950/40 border border-warning-800/60 rounded-sm flex items-start gap-2 text-xs text-warning-300">
            <AlertCircle className="w-3.5 h-3.5 text-warning-400 shrink-0 mt-0.5" />
            <span>
              Last scheduled backup failed ({formatLocalTimestamp(savedSchedule.last_run, true, serverTimezone)}):{' '}
              {savedSchedule.last_error || 'Unknown error.'}
            </span>
          </div>
        )}
      </div>

      {running && (
        <div className="space-y-1.5" aria-live="polite">
          <p className="text-xs text-fg-soft font-mono">{progressText}</p>
          <div
            className="h-1.5 w-full rounded-full bg-raised overflow-hidden"
            role="progressbar"
            aria-label="Backup progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent ?? undefined}
          >
            <div
              className={`h-full bg-accent-500 transition-all${percent === null ? ' w-1/3 animate-pulse' : ''}`}
              style={percent === null ? undefined : { width: `${percent}%` }}
            />
          </div>
        </div>
      )}

      {notice && (
        <div className="p-3 bg-success-950/40 border border-success-800/60 rounded-lg flex items-start gap-2 text-xs text-success-300">
          <Check className="w-4 h-4 text-success-400 shrink-0 mt-0.5" />
          <span className="break-all">{notice}</span>
        </div>
      )}
      {errorMsg && (
        <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
          <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
          <span>{errorMsg}</span>
        </div>
      )}

      {loaded && backups.length === 0 && !running && (
        <p className="text-xs text-fg-muted">No backups yet.</p>
      )}
      {backups.length > 0 && (
        <ul className="divide-y divide-line border border-line rounded-lg" aria-label="Database backups">
          {backups.map((item) => (
            <li
              key={item.filename}
              className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 px-3 py-2.5"
            >
              <div className="min-w-0 space-y-0.5">
                <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-fg">
                  {backupKindLabel(item)}
                  {!item.logs_included && <Badge>Settings only, no logs</Badge>}
                </p>
                <p className="text-[11px] text-fg-muted font-mono">
                  {formatLocalTimestamp(item.created_at, false, serverTimezone)}, {formatBytes(item.size_bytes)},{' '}
                  {item.days_until_expiry !== null
                    ? expiryLabel(item.days_until_expiry).toLowerCase()
                    : 'kept by schedule'}
                </p>
                <p className="text-[11px] text-fg-muted font-mono break-all">{item.filename}</p>
                {!item.logs_included && <p className="text-[11px] text-fg-muted">{SETTINGS_ONLY_NOTE}</p>}
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <a
                  href={backupDownloadUrl(item.filename)}
                  download={item.filename}
                  className={buttonClass('secondary', 'sm')}
                  aria-label={`Download ${item.filename}`}
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>Download</span>
                </a>
                <IconButton label={`Delete ${item.filename}`} variant="danger" onClick={() => setToDelete(item)}>
                  <Trash2 className="w-4 h-4" />
                </IconButton>
              </div>
            </li>
          ))}
        </ul>
      )}

      <ConfirmDialog
        isOpen={toDelete !== null}
        title="Delete this backup?"
        onCancel={() => setToDelete(null)}
        onConfirm={handleDelete}
        confirmLabel={isDeleting ? 'Deleting...' : 'Delete backup'}
        confirmIcon={<Trash2 className="w-4 h-4" />}
        confirmDisabled={isDeleting}
        cancelDisabled={isDeleting}
        look="notice"
        testId="delete-backup-dialog"
      >
        <p className="text-sm">
          {toDelete ? backupKindLabel(toDelete) : ''}, {toDelete ? formatBytes(toDelete.size_bytes) : ''}
        </p>
        <p className="text-xs text-fg-muted break-all font-mono">{toDelete?.filename}</p>
        {toDelete && !toDelete.logs_included && (
          <p className="text-xs text-fg-muted">Settings only, no logs. {SETTINGS_ONLY_NOTE}</p>
        )}
        <p className="text-xs text-fg-muted">This cannot be undone.</p>
      </ConfirmDialog>
    </Card>
  );
};

export default DatabaseBackupsCard;

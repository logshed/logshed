import React, { useCallback, useEffect, useState } from 'react';
import { AlertCircle, Archive, LogOut, RefreshCw } from 'lucide-react';
import { chooseLegacyLogs, fetchLegacyLogs } from '../../api/backups.ts';
import { fetchHealth } from '../../api/system.ts';
import { useAuth } from '../../context/AuthContext.tsx';
import { HealthResponse, LegacyLogsDetails, UpgradeStatus } from '../../types.ts';
import { formatBytes, formatDate } from '../../utils/formatters.ts';
import { Badge } from '../common/Badge.tsx';
import { Button } from '../common/Button.tsx';
import { Card, CardHeader } from '../common/Card.tsx';
import { ConfirmDialog } from '../common/ConfirmDialog.tsx';
import { LoginForm } from '../auth/LoginForm.tsx';
import { LogShedLogo } from '../common/LogShedLogo.tsx';
import { reloadPage } from '../../utils/reloadPage.ts';

/** How often the screen asks how a conversion or delete is going. */
export const LEGACY_POLL_MS = 2000;

const count = (n: number): string => n.toLocaleString('en-US');

/** What LogShed is doing once Keep them or Delete them was chosen, as the screen words it. */
export function legacyProgressText(upgrade: UpgradeStatus | null | undefined): string {
  const stage = upgrade?.stage;
  if (stage === 'converting') {
    const done = upgrade?.done ?? 0;
    const total = upgrade?.total ?? 0;
    if (total > 0) {
      return `Converting logs from before 1.4.0: ${count(done)} of ${count(total)} (${Math.floor((done * 100) / total)}%).`;
    }
    return 'Converting logs from before 1.4.0.';
  }
  if (stage === 'deleting') return 'Deleting logs from before 1.4.0.';
  if (stage === 'shrinking') return 'Shrinking the database.';
  return 'Starting LogShed.';
}

const WorkingView: React.FC<{ health: HealthResponse }> = ({ health }) => (
  <Card>
    <CardHeader as="h2" icon={<RefreshCw />} title="Logs from before 1.4.0" />
    <p className="text-sm text-accent-400 font-mono" aria-live="polite">
      {legacyProgressText(health.upgrade)}
    </p>
    <p className="text-xs text-fg-soft">
      <strong>Do not restart or stop the container.</strong> LogShed opens by itself when it is done.
    </p>
  </Card>
);

export const LegacyLogsScreen: React.FC<{ initialHealth: HealthResponse }> = ({ initialHealth }) => {
  const { isAuthenticated, isLoading, logout } = useAuth();
  const [health, setHealth] = useState<HealthResponse>(initialHealth);
  const [details, setDetails] = useState<LegacyLogsDetails | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [isSending, setIsSending] = useState<boolean>(false);
  const [isChecking, setIsChecking] = useState<boolean>(false);
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);

  const working = health.upgrade?.stage !== 'choose';

  const loadDetails = useCallback(async () => {
    setIsChecking(true);
    try {
      const next = await fetchLegacyLogs();
      if (next.status === 'legacy_logs' && next.stage === 'choose') {
        setDetails(next);
      } else {
        // Another tab already chose: follow it (or open LogShed if it is done)
        const current = await fetchHealth();
        if (current.status === 'legacy_logs') setHealth(current);
        else reloadPage();
      }
    } catch (err: any) {
      setErrorMsg(err.message || 'Could not load the logs from before 1.4.0.');
    } finally {
      setIsChecking(false);
    }
  }, []);

  useEffect(() => {
    if (isAuthenticated && !working) loadDetails();
  }, [isAuthenticated, working, loadDetails]);

  // Follow a conversion or delete until LogShed is ready (then open it) or back at the choice
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(async () => {
      try {
        const next = await fetchHealth();
        if (next.status === 'legacy_logs') {
          setHealth(next);
        } else {
          reloadPage();
        }
      } catch {
        // The server may be restarting; ask again at the next tick
      }
    }, LEGACY_POLL_MS);
    return () => clearInterval(timer);
  }, [working]);

  const choose = async (action: 'convert' | 'delete') => {
    setConfirmDelete(false);
    setErrorMsg(null);
    setIsSending(true);
    try {
      await chooseLegacyLogs(action);
      setDetails(null);
      setHealth({
        status: 'legacy_logs',
        upgrade: {
          stage: action === 'convert' ? 'converting' : 'deleting',
          done: details?.converted ?? 0,
          total: details?.count ?? 0,
          from_schema: 0,
          target_schema: 0,
        },
      });
    } catch (err: any) {
      setErrorMsg(err.message || 'Could not start.');
    } finally {
      setIsSending(false);
    }
  };

  const shell = (content: React.ReactNode) => (
    <main className="min-h-screen bg-canvas flex flex-col items-center p-3 sm:p-6">
      <div className="w-full max-w-2xl space-y-4">
        <div className="flex items-center gap-2 pt-2">
          <LogShedLogo className="w-6 h-6 text-accent-500" />
          <h1 className="text-base font-bold text-fg-strong">LogShed</h1>
          {isAuthenticated && (
            <Button size="sm" variant="ghost" className="ml-auto" onClick={logout} icon={<LogOut className="w-3.5 h-3.5" />}>
              Sign out
            </Button>
          )}
        </div>
        {content}
      </div>
    </main>
  );

  if (working) return shell(<WorkingView health={health} />);
  if (isLoading) return shell(<p className="text-xs text-fg-muted font-mono">Loading...</p>);
  if (!isAuthenticated) {
    return (
      <LoginForm
        notice={
          <div className="p-3 bg-warning-950/40 border border-warning-800/60 rounded-lg flex items-start gap-2 text-xs text-warning-300">
            <Archive className="w-4 h-4 text-warning-400 shrink-0 mt-0.5" />
            <span>
              This database still holds logs received before LogShed 1.4.0, which LogShed {initialHealth.upgrade?.target_release}{' '}
              cannot read where they are. Sign in to keep or delete them. It is not receiving logs until then.
            </span>
          </div>
        }
      />
    );
  }

  const d = details;
  const tz = d?.server_timezone ?? undefined;
  const range = d?.oldest && d?.newest ? ` (${formatDate(d.oldest, tz)} to ${formatDate(d.newest, tz)})` : '';
  const keepNeeded = d?.keep_needed_bytes ?? 0;
  const free = d?.free_bytes ?? 0;
  const deleteNeeded = d?.delete_needed_bytes ?? 0;
  const tooLittleSpace = Boolean(d && d.free_bytes != null && free < keepNeeded);
  // Delete them never needs more than Keep them, so Check again is beside Keep them for both
  const tooLittleToDelete = Boolean(d && d.free_bytes != null && free < deleteNeeded);
  const spaceText = (needed: number, tooLittle: boolean) => {
    const figures = `Needs about ${formatBytes(needed)} free; ${formatBytes(free)} is free.`;
    if (!tooLittle) return figures;
    return <strong className="text-warning-300">{figures} Free some space, then press Check again.</strong>;
  };

  return shell(
    <>
      <Card>
        <CardHeader as="h2" icon={<Archive />} title="Logs from before 1.4.0 need a decision" />
        {d && d.count != null ? (
          <div className="space-y-3 text-xs text-fg-soft">
            <p className="text-sm text-fg">
              This database still holds {count(d.count)} logs received before LogShed 1.4.0{range}. LogShed{' '}
              {health.upgrade?.target_release} cannot read them where they are, so it waits here until you keep or delete them.
              It is not receiving logs until then.
            </p>
            {d.converted > 0 && (
              <p>
                <strong className="text-fg">
                  {count(d.converted)} of {count(d.count)} already converted; Keep them continues from there.
                </strong>
              </p>
            )}
          </div>
        ) : (
          <p className="text-xs text-fg-muted font-mono">Loading the logs from before 1.4.0...</p>
        )}
      </Card>

      {(errorMsg || d?.error) && (
        <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
          <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
          <span>{errorMsg || `The last attempt stopped: ${d?.error}`}</span>
        </div>
      )}

      <Card>
        <CardHeader as="h2" title="What you can do" />
        <div className="space-y-4 text-xs text-fg-soft">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="primary" onClick={() => choose('convert')} disabled={isSending || !d || tooLittleSpace}>
                Keep them
              </Button>
              <Badge tone="accent">Recommended</Badge>
              {tooLittleSpace && (
                <Button variant="secondary" size="sm" onClick={loadDetails} disabled={isChecking}>
                  Check again
                </Button>
              )}
            </div>
            <p className="text-fg-muted">
              Copies them into the daily log files LogShed uses now, then shrinks the database.{' '}
              {d && spaceText(keepNeeded, tooLittleSpace)}{' '}
              Logs sent through the HTTP ingest API are shown as syslog.
            </p>
          </div>
          <div className="space-y-1.5">
            <Button variant="danger-soft" onClick={() => setConfirmDelete(true)} disabled={isSending || !d || tooLittleToDelete}>
              Delete them
            </Button>
            <p className="text-fg-muted">
              Removes these logs for good, then shrinks the database. {deleteNeeded > 0 && spaceText(deleteNeeded, tooLittleToDelete)}
            </p>
          </div>
        </div>
      </Card>

      <ConfirmDialog
        isOpen={confirmDelete}
        title="Delete logs from before 1.4.0?"
        onCancel={() => setConfirmDelete(false)}
        onConfirm={() => choose('delete')}
        confirmLabel="Delete them"
        testId="delete-legacy-dialog"
      >
        <p className="text-sm">
          Delete {count(d?.count ?? 0)} logs from before 1.4.0? This cannot be undone, and LogShed's upgrade backups do not hold logs.
        </p>
        <p className="text-xs text-fg-muted">To keep a copy, stop the container and copy the data folder first.</p>
      </ConfirmDialog>
    </>
  );
};

export default LegacyLogsScreen;

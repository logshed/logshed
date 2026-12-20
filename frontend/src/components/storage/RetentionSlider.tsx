import React, { useEffect, useState } from 'react';
import { Clock, AlertCircle } from 'lucide-react';
import { fetchPrunePreview, triggerManualPrune } from '../../api/system.ts';
import { formatBytes } from '../../utils/formatters.ts';
import { PrunePreview, PruneResponse } from '../../types.ts';
import { Card, CardHeader } from '../common/Card.tsx';
import { CardSaveFooter } from '../common/CardSaveFooter.tsx';
import { EnvLock } from '../common/EnvLock.tsx';
import { ToggleChip } from '../common/ToggleChip.tsx';
import { PrunePreviewModal } from './PrunePreviewModal.tsx';
import { useFlash } from '../../utils/hooks.ts';
import { Tooltip } from '../common/Tooltip.tsx';
import { DayFileSize, retentionEstimate } from '../../utils/retentionEstimate.ts';

interface RetentionSliderProps {
  retentionDays: number;
  maxRetentionDays?: number;
  /** The variable that sets retention (MAX_RETENTION_DAYS), if any: the slider is then locked at its value. */
  retentionLockedBy?: string;
  onSaveRetention: (days: number) => Promise<void>;
  onPruneCompleted?: () => void;
  /** Told whether the slider differs from the saved retention, for the app's leave prompt. */
  onDirtyChange?: (dirty: boolean) => void;
  /** Set to this card's save, for the leave prompt's Save. */
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
  /** The day files' sizes, for the estimate of the disk the chosen retention needs. */
  logFiles?: DayFileSize[];
  diskFreeBytes?: number;
}

/**
 * Where a mark for value sits under a range input: under the middle of the thumb at that value. The
 * thumb travels from half its width in from the left edge to half its width in from the right, so
 * a plain percentage of the full width is off by up to half a thumb near the ends.
 */
export function sliderMarkLeft(value: number, min: number, max: number): string {
  const fraction = max === min ? 0 : (value - min) / (max - min);
  return `calc(var(--range-thumb-size) / 2 + (100% - var(--range-thumb-size)) * ${fraction})`;
}

export const RetentionSlider: React.FC<RetentionSliderProps> = ({
  retentionDays,
  maxRetentionDays = 30,
  retentionLockedBy,
  onSaveRetention,
  onPruneCompleted,
  onDirtyChange,
  saveTriggerRef,
  logFiles,
  diskFreeBytes,
}) => {
  const min = 1;
  const max = Math.max(1, maxRetentionDays || 30);
  const clampDays = (d: number) => Math.min(Math.max(d || 14, min), max);

  const [days, setDays] = useState<number>(() => clampDays(retentionDays));
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [saveSuccess, flashSaveSuccess, setSaveSuccess] = useFlash<true>(2500);
  // A failed save, shown beside Save; errorMsg (above the slider) is for a purge after a save
  const [saveError, setSaveError] = useState<string | null>(null);

  const [isPruning, setIsPruning] = useState<boolean>(false);
  const [pruneResult, setPruneResult] = useState<PruneResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [preview, setPreview] = useState<PrunePreview | null>(null);
  const estimate = retentionEstimate(days, logFiles, diskFreeBytes);

  const closePreview = () => {
    setPreview(null);
  };

  const saveRetention = async () => {
    await onSaveRetention(days);
    flashSaveSuccess(true);
  };

  const runPrune = async () => {
    setIsPruning(true);
    try {
      const res = await triggerManualPrune();
      setPruneResult(res);
      if (onPruneCompleted) onPruneCompleted();
    } finally {
      setIsPruning(false);
    }
  };

  // Resolves true once saved, false when nothing was saved: the save failed, or lowering the
  // retention first needs the preview of what it would delete (now open)
  const handleSave = async (): Promise<boolean> => {
    try {
      setIsSaving(true);
      setErrorMsg(null);
      setSaveError(null);
      setSaveSuccess(null);
      if (days < retentionDays) {
        // Lowering retention can delete data: show what would go before saving
        let result: PrunePreview;
        try {
          result = await fetchPrunePreview(days);
        } catch (err: any) {
          setSaveError(err.message || 'Could not check what a lower retention period would delete. Nothing was saved.');
          return false;
        }
        // Old metric samples are removed at every cleanup regardless of retention, so
        // they alone do not justify interrupting a save.
        if (result.total - result.metrics > 0) {
          setPreview(result);
          return false;
        }
      }
      await saveRetention();
      return true;
    } catch (err: any) {
      setSaveError(err.message || 'Failed to update retention period.');
      return false;
    } finally {
      setIsSaving(false);
    }
  };

  const handleSaveAndDeleteLater = async () => {
    closePreview();
    try {
      setIsSaving(true);
      setErrorMsg(null);
      await saveRetention();
    } catch (err: any) {
      setSaveError(err.message || 'Failed to update retention period.');
    } finally {
      setIsSaving(false);
    }
  };

  const handleSaveAndDeleteNow = async () => {
    try {
      setIsSaving(true);
      setErrorMsg(null);
      try {
        await saveRetention();
      } catch (err: any) {
        setSaveError(err.message || 'Failed to update retention period.');
        return;
      }
      try {
        await runPrune();
      } catch (err: any) {
        // The new retention is already saved: only the immediate purge failed
        setErrorMsg(
          err?.status === 409
            ? 'Retention saved. Purge is busy, try again shortly.'
            : `Retention saved, but the purge failed: ${err?.message || 'unknown error'}`
        );
      }
    } finally {
      setIsSaving(false);
      closePreview();
    }
  };

  const retentionOverridden = Boolean(retentionLockedBy);
  const isDirty = days !== retentionDays && !retentionOverridden;
  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  useEffect(() => {
    if (!saveTriggerRef) return;
    saveTriggerRef.current = () => (isDirty ? handleSave() : Promise.resolve(true));
    return () => {
      saveTriggerRef.current = null;
    };
  });

  const handleDiscard = () => {
    setDays(clampDays(retentionDays));
    setSaveError(null);
    setSaveSuccess(null);
  };

  const handleCancelPreview = () => {
    // Nothing was saved, so return the slider to the saved retention
    setDays(clampDays(retentionDays));
    closePreview();
  };

  // Base presets: [3, 7, 14, 30]
  // Include higher presets up to maxRetentionDays if configured
  const candidatePresets = [3, 7, 14, 30, 60, 90, 180, 365];
  const presets = candidatePresets.filter((p) => p <= max);
  if (!presets.includes(max)) {
    presets.push(max);
  }
  presets.sort((a, b) => a - b);

  // Sync internal state if prop updates
  React.useEffect(() => {
    setDays(clampDays(retentionDays));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- clampDays is a new function each render; listing it would reset the slider while it is dragged
  }, [retentionDays]);

  React.useEffect(() => {
    setDays((prev) => clampDays(prev));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- clampDays reads only min and max, listed here
  }, [max, min]);

  return (
    <Card>
      <CardHeader
        icon={<Clock />}
        title="Log Retention Policy"
        help={
          'Cleanup runs at start-up and a few minutes after each midnight UTC, and deletes old logs and history.\n\n' +
          'Logs are kept in one file per UTC day, by the time LogShed received them. A day\'s file is deleted whole ' +
          'once the whole day is older than the retention, so a log can stay up to a day longer (Log Files lists ' +
          'each day and when it goes).\n\n' +
          'Lowering retention shows what would be deleted, and lets you delete it now or at the next cleanup. Day ' +
          'files are compacted automatically after large partial deletes.'
        }
        actions={
          <span className="font-mono text-xs text-accent-400 font-bold">
            {days} Day{days === 1 ? '' : 's'}
          </span>
        }
      />

      {errorMsg && (
        <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
          <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
          <span>{errorMsg}</span>
        </div>
      )}

      {/* Override Notice & Badge */}
      {retentionOverridden && (
        <div className="space-y-1.5 pt-0.5">
          <div>
            <EnvLock id="env-lock-retention-days" envVar={retentionLockedBy} />
          </div>
          {max > 30 && (
            <p className="text-[11px] text-fg-muted leading-relaxed">
              Over 30 days needs more disk and can slow searches.
            </p>
          )}
        </div>
      )}

      {/* Preset Quick-Select Buttons */}
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11px] text-fg-muted font-medium mr-1">Presets:</span>
        {presets.map((preset) => (
          <ToggleChip
            key={preset}
            selected={days === preset}
            mono
            disabled={retentionOverridden}
            onClick={() => !retentionOverridden && setDays(preset)}
          >
            {preset} Day{preset === 1 ? '' : 's'}
          </ToggleChip>
        ))}
      </div>

      {/* Slider Control */}
      <div className="relative pt-1 pb-2">
        <input
          type="range"
          aria-label="Retention period in days"
          aria-valuetext={`${days} day${days === 1 ? '' : 's'}`}
          aria-describedby={retentionOverridden ? 'env-lock-retention-days' : undefined}
          min={min}
          max={max}
          value={days}
          disabled={retentionOverridden}
          onChange={(e) => !retentionOverridden && setDays(parseInt(e.target.value, 10))}
          className={`w-full accent-accent-500 h-2 rounded-lg ${
            retentionOverridden ? 'opacity-40 cursor-not-allowed' : 'cursor-pointer'
          }`}
        />
        <div className="relative h-6 text-[10px] font-mono text-fg-muted mt-1 select-none">
          {presets.map((val) => {
            return (
              <Tooltip key={val} content={`Set retention to ${val} day${val === 1 ? '' : 's'}`}>
                <div
                  style={{ left: sliderMarkLeft(val, min, max) }}
                  onClick={() => !retentionOverridden && setDays(val)}
                  onKeyDown={(e) => {
                    if (!retentionOverridden && (e.key === 'Enter' || e.key === ' ')) {
                      e.preventDefault();
                      setDays(val);
                    }
                  }}
                  role="button"
                  aria-disabled={retentionOverridden || undefined}
                  tabIndex={retentionOverridden ? -1 : 0}
                  className={`absolute -translate-x-1/2 flex flex-col items-center group transition ${
                    retentionOverridden
                      ? 'cursor-not-allowed opacity-40'
                      : 'cursor-pointer hover:text-accent-400 focus:text-accent-400'
                  }`}
                >
                  <div
                    className={`w-0.5 h-1.5 mb-0.5 transition ${
                      days === val ? 'bg-accent-400' : 'bg-neutral-600 group-hover:bg-neutral-400'
                    }`}
                  />
                  <span
                    className={`transition whitespace-nowrap ${
                      days === val ? 'text-accent-400 font-bold' : 'group-hover:text-fg-soft'
                    }`}
                  >
                    {`${val}d`}
                  </span>
                </div>
              </Tooltip>
            );
          })}
        </div>
      </div>

      {/* What the chosen retention needs on disk at the recent rate (announced as the slider moves) */}
      <div className="text-[11px] space-y-0.5" aria-live="polite" data-testid="retention-estimate">
        <p className="text-fg-muted">{estimate.text}</p>
        {estimate.diskFull && <p className="text-warning-400">{estimate.diskFull}</p>}
      </div>

      {/* Save and Discard, shown while the slider differs from the saved retention */}
      <CardSaveFooter
        cardName="Log Retention Policy"
        isDirty={isDirty}
        state={{ isSaving, saved: saveSuccess ? { notice: null } : null, error: saveError }}
        onDiscard={handleDiscard}
        onSave={() => void handleSave()}
      />

      {/* Prune Result Banner */}
      {pruneResult && (
        <div className="p-3 bg-canvas border border-success-900/60 rounded-lg text-xs font-mono text-fg-soft">
          <span className="text-success-400 font-semibold block mb-1">Prune Completed Successfully:</span>
          <div className="grid grid-cols-2 gap-2 text-[11px]">
            <div>Deleted Logs: <span className="text-fg-strong">{pruneResult.deleted_logs}</span></div>
            <div>Deleted History Entries: <span className="text-fg-strong">{pruneResult.deleted_history}</span></div>
            <div>Deleted AI Audit Records: <span className="text-fg-strong">{pruneResult.deleted_ai_audit}</span></div>
            <div>Deleted Metrics: <span className="text-fg-strong">{pruneResult.deleted_metrics}</span></div>
            <div>Current DB Footprint: <span className="text-fg-strong">{formatBytes(pruneResult.metrics.db_size_bytes)}</span></div>
          </div>
        </div>
      )}

      {/* Retention Preview Modal */}
      <PrunePreviewModal
        isOpen={preview !== null}
        preview={preview}
        days={days}
        busy={isSaving || isPruning}
        onDeleteNow={handleSaveAndDeleteNow}
        onDeleteLater={handleSaveAndDeleteLater}
        onCancel={handleCancelPreview}
      />
    </Card>
  );
};


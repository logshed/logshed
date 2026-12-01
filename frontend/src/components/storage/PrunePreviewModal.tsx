import React from 'react';
import { Trash2, Clock, RefreshCw } from 'lucide-react';
import { Modal } from '../common/Modal.tsx';
import { Button } from '../common/Button.tsx';
import { PrunePreview } from '../../types.ts';
import { formatLocalTimestamp } from '../../utils/formatters.ts';
import { useServerTimezone } from '../../utils/hooks.ts';

interface PrunePreviewModalProps {
  isOpen: boolean;
  preview: PrunePreview | null;
  /** Retention in days that the preview was calculated for. */
  days: number;
  busy: boolean;
  onDeleteNow: () => void;
  onDeleteLater: () => void;
  onCancel: () => void;
}

/** Describes when the next daily cleanup runs, in plain terms. */
export const describeNextCleanup = (nextCleanupAt?: string | null, now: number = Date.now()): string => {
  if (!nextCleanupAt) {
    return 'at the next startup or within 24 hours';
  }
  const diffMs = new Date(nextCleanupAt).getTime() - now;
  if (!Number.isFinite(diffMs)) {
    return 'at the next startup or within 24 hours';
  }
  if (diffMs <= 60 * 1000) {
    return 'within the next minute';
  }
  const minutes = Math.round(diffMs / 60000);
  if (minutes < 60) {
    return `in about ${minutes} minute${minutes === 1 ? '' : 's'}`;
  }
  const hours = Math.round(minutes / 60);
  return `in about ${hours} hour${hours === 1 ? '' : 's'}`;
};

const formatCount = (n: number) => n.toLocaleString();

export const PrunePreviewModal: React.FC<PrunePreviewModalProps> = ({
  isOpen,
  preview,
  days,
  busy,
  onDeleteNow,
  onDeleteLater,
  onCancel,
}) => {
  const serverTimezone = useServerTimezone();
  if (!preview) return null;

  const rows: { label: string; count: number }[] = [
    { label: 'Logs', count: preview.logs },
    { label: 'Alert history entries', count: preview.history_alerts },
    { label: 'On-demand analyses', count: preview.history_on_demand },
    { label: 'Daily digests', count: preview.history_digests },
    { label: 'Maintenance windows', count: preview.history_maintenance },
    { label: 'AI audit records', count: preview.ai_audit },
    { label: 'Old storage metric samples', count: preview.metrics },
  ].filter((r) => r.count > 0);

  const nothingToDelete = preview.total === 0;
  const cutoffText = formatLocalTimestamp(preview.cutoff, true, serverTimezone);

  return (
    <Modal
      isOpen={isOpen}
      onClose={() => !busy && onCancel()}
      title="Lower Retention Period"
      maxWidth="max-w-md"
    >
      <div className="space-y-4 text-xs text-fg-soft">
        {nothingToDelete ? (
          <p className="leading-relaxed">
            Nothing is older than the {days}-day retention period, so there is nothing to purge right now.
          </p>
        ) : (
          <>
            <p className="leading-relaxed">
              Lowering retention to {days} day{days === 1 ? '' : 's'} means the following older than {cutoffText} will be permanently deleted:
            </p>
            <ul
              className="space-y-1.5 bg-canvas border border-line-subtle rounded-lg p-3 text-[11px]"
              data-testid="prune-preview-list"
            >
              {rows.map((r) => (
                <li key={r.label} className="flex items-center justify-between gap-3">
                  <span className="text-fg-muted">{r.label}</span>
                  <span className="text-fg-strong font-mono">{formatCount(r.count)}</span>
                </li>
              ))}
            </ul>
            <p className="text-[11px] text-fg-muted leading-relaxed">
              Counts are taken right now and may differ slightly when the deletion runs.
            </p>
          </>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-2 border-t border-line-subtle">
          <Button onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
          <Button
            onClick={onDeleteLater}
            disabled={busy}
            title={`Saves the new retention. The next daily cleanup runs ${describeNextCleanup(preview.next_cleanup_at)}.`}
            icon={<Clock className="w-3.5 h-3.5" />}
          >
            Delete at Next Daily Cleanup
          </Button>
          {!nothingToDelete && (
            <Button
              variant="danger"
              onClick={onDeleteNow}
              disabled={busy}
              icon={busy ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
            >
              Save and Delete Now
            </Button>
          )}
        </div>

        {!nothingToDelete && (
          <p className="text-[11px] text-fg-muted leading-relaxed">
            The next daily cleanup runs {describeNextCleanup(preview.next_cleanup_at)}.
          </p>
        )}
      </div>
    </Modal>
  );
};

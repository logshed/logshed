import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Eye, RefreshCw } from 'lucide-react';
import { previewDeleteLogRows } from '../../api/logs.ts';
import type { LogDeleteParams, LogEntry } from '../../types.ts';
import { formatLocalTimestamp, stripAnsi } from '../../utils/formatters.ts';
import { Button } from '../common/Button.tsx';
import { Modal } from '../common/Modal.tsx';
import { SeverityBadge } from '../common/SeverityBadge.tsx';

/** Logs asked for per page: the first page and each Load more. */
export const PREVIEW_PAGE_SIZE = 50;

interface DeletePreviewModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** The criteria the card counted, sent unchanged so the rows are the ones the delete removes. */
  criteria: LogDeleteParams;
  matchedCount: number;
  timeZone?: string;
}

type Position = { before_ts: string; before_id: number };

/**
 * The newest logs a targeted delete would remove, PREVIEW_PAGE_SIZE at a time, read-only. The
 * card's criteria cannot change while it is open, so its pages all come from one filter.
 */
export const DeletePreviewModal: React.FC<DeletePreviewModalProps> = ({
  isOpen,
  onClose,
  criteria,
  matchedCount,
  timeZone,
}) => {
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [next, setNext] = useState<Position | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Each opening counts up, so a page that arrives after its modal closed is dropped
  const generation = useRef(0);

  const loadPage = useCallback(async (position: Position | null) => {
    const asked = generation.current;
    setIsLoading(true);
    setError(null);
    try {
      const res = await previewDeleteLogRows(criteria, { limit: PREVIEW_PAGE_SIZE, ...(position ?? {}) });
      if (asked !== generation.current) return;
      setLogs((prev) => (position ? [...prev, ...res.logs] : res.logs));
      setNext(
        res.next_before_ts != null && res.next_before_id != null
          ? { before_ts: res.next_before_ts, before_id: res.next_before_id }
          : null,
      );
    } catch (err: any) {
      if (asked !== generation.current) return;
      setError(err.message || 'Failed to load the matching logs.');
    } finally {
      if (asked === generation.current) setIsLoading(false);
    }
  }, [criteria]);

  useEffect(() => {
    if (!isOpen) return;
    generation.current += 1;
    setLogs([]);
    setNext(null);
    loadPage(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loads once per opening; the criteria cannot change while it is open
  }, [isOpen]);

  const handleClose = () => {
    generation.current += 1;
    onClose();
  };

  // Logs that arrived since the count can make the list longer than it
  const total = Math.max(matchedCount, logs.length);

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title="Logs to Delete"
      icon={<Eye />}
      maxWidth="max-w-4xl"
      testId="delete-preview-modal"
    >
      <div className="space-y-3 text-xs">
        <p className="text-fg-muted" role="status" data-testid="delete-preview-summary">
          {logs.length > 0
            ? `Showing ${logs.length.toLocaleString()} of ${total.toLocaleString()} matching ${total === 1 ? 'log' : 'logs'}, newest first.`
            : isLoading
              ? 'Loading matching logs...'
              : error
                ? ''
                : 'No matching logs now.'}
        </p>

        {error && (
          <p role="alert" className="text-danger-400">
            {error}
          </p>
        )}

        {logs.length > 0 && (
          <ul
            aria-label="Matching logs"
            className="bg-canvas border border-line rounded-lg divide-y divide-line-subtle font-mono text-[11px]"
          >
            {logs.map((log) => (
              <li key={log.id} className="p-2 space-y-1 min-w-0" data-testid="delete-preview-row">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-fg-muted">
                  <span className="shrink-0">{formatLocalTimestamp(log.timestamp, true, timeZone)}</span>
                  <SeverityBadge severity={log.severity} className="shrink-0" />
                  <span className="min-w-0 break-words">
                    {log.source_alias || log.source_ip}
                    {log.app_name ? ` / ${log.app_name}` : ''}
                  </span>
                </div>
                <div className="text-fg-soft break-words whitespace-pre-wrap">{stripAnsi(log.message)}</div>
              </li>
            ))}
          </ul>
        )}

        {(next || (isLoading && logs.length > 0)) && (
          <div className="flex justify-center">
            <Button
              variant="secondary"
              size="sm"
              onClick={() => next && loadPage(next)}
              disabled={isLoading}
              icon={isLoading ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : undefined}
            >
              {isLoading ? 'Loading...' : 'Load more'}
            </Button>
          </div>
        )}
      </div>
    </Modal>
  );
};

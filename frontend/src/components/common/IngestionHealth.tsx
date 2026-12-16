import React, { useCallback, useEffect, useRef, useState } from 'react';
import { HealthResponse } from '../../types.ts';
import type { NearLimitReason } from '../../utils/nearLimit.ts';
import { describeSyslogTls } from '../../utils/syslogTls.ts';
import { Tooltip } from './Tooltip.tsx';

// The health dot turns amber once, on every poll for NEAR_LIMIT_DURATION_MS, the 95th percentile loop lag
// is at or above LOOP_LAG_WARNING_MS, or the ingestion queue holds at least QUEUE_WARNING_DEPTH logs (half
// of the server's 10,000) or Lost has grown since the previous poll
export const LOOP_LAG_WARNING_MS = 50;
export const QUEUE_WARNING_DEPTH = 5000;
export const NEAR_LIMIT_DURATION_MS = 30000;

export const getNearLimitTooltip = (reason: NearLimitReason): string => {
  const seconds = NEAR_LIMIT_DURATION_MS / 1000;
  const loop = `its event loop has been running at least ${LOOP_LAG_WARNING_MS} ms late (95th percentile) for ${seconds} seconds, so syslog may be read late and UDP messages lost`;
  const queue = `its ingestion queue has held at least ${QUEUE_WARNING_DEPTH.toLocaleString('en-US')} logs, or lost logs because it was full, for ${seconds} seconds, so logs arrive faster than they can be stored`;
  const cause = reason === 'loop' ? loop : reason === 'queue' ? queue : `${loop}, and ${queue}`;
  return `LogShed is near its processing limit: ${cause}. Reduce the log volume or the number of rules, drop noisy logs with drop rules, or send over TCP.`;
};

export const LOOP_LAG_HELP =
  `Loop lag is how late LogShed gets to its work. Healthy: a few ms at the 95th percentile ` +
  `(short spikes in the max are normal). At ${LOOP_LAG_WARNING_MS} ms or more for ` +
  `${NEAR_LIMIT_DURATION_MS / 1000} s, LogShed is near its processing limit: syslog is read late ` +
  `and UDP messages can be lost.`;

const count = (n: number | null | undefined) => (n ?? 0).toLocaleString('en-US');

interface IngestionHealthProps {
  health: HealthResponse;
  nearLimit: NearLimitReason | null;
  /** The page shown: the popover closes when it changes. */
  page?: string;
  /** The server's time zone, for the certificate's expiry date. */
  timeZone?: string;
}

/**
 * The navbar's rate figure, a button that opens the ingestion health popover: rate, queue, the logs
 * lost since start, the event loop lag and syslog over TLS, with what the amber state means. It closes on Esc (focus
 * back on the button), a click outside or focus leaving it, and its figures follow each health poll.
 */
export const IngestionHealth: React.FC<IngestionHealthProps> = ({ health, nearLimit, page, timeZone }) => {
  const [isOpen, setIsOpen] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!isOpen) return;
    // Captured and marked handled, so the same Esc does not also clear the Console histogram's pinned bar
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setIsOpen(false);
        buttonRef.current?.focus();
      }
    };
    document.addEventListener('keydown', handleKeyDown, true);
    return () => document.removeEventListener('keydown', handleKeyDown, true);
  }, [isOpen]);

  // The phone's bottom tabs sit above the backdrop, so a tap there changes page without an outside click
  useEffect(() => {
    setIsOpen(false);
  }, [page]);

  const handleBlur = useCallback((e: React.FocusEvent<HTMLDivElement>) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setIsOpen(false);
  }, []);

  const hasLag = typeof health.loop_lag_p95_ms === 'number';
  const degraded = health.status !== 'ok';
  const tls = health.syslog_tls ? describeSyslogTls(health.syslog_tls, timeZone) : null;
  const status = degraded ? 'Degraded' : nearLimit ? 'Near its limit' : tls?.attention ? 'Check syslog TLS' : 'Healthy';
  const statusClass = degraded || nearLimit || tls?.attention ? 'text-warning-400' : 'text-success-400';
  const rows: [string, React.ReactNode][] = [
    ['Rate', `${(health.ingest_rate ?? 0).toFixed(1)} logs/s`],
    ['Queue', `${count(health.queue_depth)} logs waiting`],
    ['Lost', `${count(health.dropped_logs)} (queue full)`],
  ];
  if (typeof health.udp_receive_errors === 'number') {
    rows.push(['UDP lost', `${count(health.udp_receive_errors)} (receive buffer full)`]);
  }
  if (hasLag) {
    rows.push([
      'Loop lag',
      `${health.loop_lag_ms ?? 0} ms now, ${health.loop_lag_p95_ms} ms 95th percentile, ${health.loop_lag_max_ms ?? 0} ms max`,
    ]);
  }
  if (tls) {
    rows.push([
      'Syslog TLS',
      <span data-testid="syslog-tls" className={tls.attention ? 'text-warning-400' : undefined}>
        {tls.text}
        {tls.detail && (
          <span title={tls.detail} className="block font-sans text-fg-muted line-clamp-2 break-words">
            {tls.detail}
          </span>
        )}
      </span>,
    ]);
  }

  return (
    <div className="relative" onBlur={handleBlur}>
      <Tooltip content="Ingestion health" tapToOpen={false}>
        <button
          ref={buttonRef}
          type="button"
          onClick={() => setIsOpen((prev) => !prev)}
          aria-haspopup="dialog"
          aria-expanded={isOpen}
          aria-controls="ingestion-health"
          className="relative max-sm:after:absolute max-sm:after:inset-x-0 max-sm:after:-inset-y-2.5 max-sm:after:content-[''] text-[11px] sm:text-xs font-mono whitespace-nowrap rounded-xs cursor-pointer text-fg-muted hover:text-fg-soft focus:outline-hidden focus-visible:ring-1 focus-visible:ring-accent-500"
        >
          <span className="hidden sm:inline">Rate:{' '}</span>
          <span className="text-fg">{(health.ingest_rate ?? 0).toFixed(1)} logs/s</span>
        </button>
      </Tooltip>
      {isOpen && (
        <div
          aria-hidden="true"
          data-no-pull-refresh
          className="fixed inset-0 z-40 bg-transparent"
          onClick={(e) => {
            e.stopPropagation();
            setIsOpen(false);
          }}
        />
      )}
      {isOpen && (
        <div
          id="ingestion-health"
          role="dialog"
          aria-label="Ingestion health"
          tabIndex={-1}
          className="max-sm:fixed max-sm:inset-x-2 max-sm:top-12 sm:absolute sm:left-0 sm:top-full sm:mt-2 sm:w-96 max-h-[calc(100dvh-8rem)] overflow-y-auto bg-surface border border-line rounded-md shadow-xl p-3 z-50 font-sans text-xs select-text touch-auto focus:outline-hidden"
        >
          <div className="flex items-center justify-between gap-2 mb-2">
            <p className="font-semibold text-fg">Ingestion health</p>
            <span data-testid="ingestion-status" className={`font-medium ${statusClass}`}>{status}</span>
          </div>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
            {rows.map(([label, value]) => (
              <React.Fragment key={label}>
                <dt className="text-fg-muted">{label}</dt>
                <dd className="font-mono text-fg">{value}</dd>
              </React.Fragment>
            ))}
          </dl>
          <p className="mt-2.5 pt-2.5 border-t border-line-subtle text-fg-muted leading-snug">
            {degraded
              ? 'The health check failed or LogShed could not be reached.'
              : nearLimit
                ? getNearLimitTooltip(nearLimit)
                : 'Lost and UDP lost count since LogShed started. Drop rules are counted separately.'}
          </p>
          {hasLag && !degraded && <p className="mt-1.5 text-fg-muted leading-snug">{LOOP_LAG_HELP}</p>}
        </div>
      )}
    </div>
  );
};

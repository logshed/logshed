import React from 'react';
import { formatAgo, formatLocalTimestamp } from '../../utils/formatters.ts';
import { Tooltip } from './Tooltip.tsx';

/**
 * When a source last sent a log, as "12s ago" with the full time (server time zone) on hover,
 * or "Not seen" when no log has arrived from it since LogShed began recording this (1.4.0).
 */
export const LastSeen: React.FC<{ at?: string | null; now: number; timeZone?: string }> = ({ at, now, timeZone }) =>
  at ? (
    <Tooltip content={`Last log received ${formatLocalTimestamp(at, true, timeZone)}`}>
      <span className="whitespace-nowrap">
        {formatAgo(at, now)}
      </span>
    </Tooltip>
  ) : (
    <Tooltip content="No log received from this source since LogShed 1.4.0">
      <span className="whitespace-nowrap text-fg-muted">
        Not seen
      </span>
    </Tooltip>
  );

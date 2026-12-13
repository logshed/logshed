import React from 'react';
import { Sparkles, CheckSquare, Square } from 'lucide-react';
import { LogEntry } from '../../types.ts';
import { SeverityBadge } from '../common/SeverityBadge.tsx';
import { HostName, selfReportedTitle } from './HostName.tsx';

import type { ProcessedLogEntry } from '../../utils/logEntry.ts';
import { Tooltip } from '../common/Tooltip.tsx';

export type { ProcessedLogEntry };

// Desktop column layout, shared by the table header and every row so they stay aligned. The time,
// host and app widths are CSS variables the Console sets on the box around them (useColumnWidths),
// so resizing a column restyles that box and no row; the fallbacks are the default widths.
// Without AI the last (row actions) column is dropped.
export const LOG_GRID_COLS_WITH_AI =
  'grid-cols-[32px_var(--col-time,120px)_var(--col-sev,69px)_var(--col-host,130px)_var(--col-app,130px)_1fr_60px]';
export const LOG_GRID_COLS_WITHOUT_AI =
  'grid-cols-[32px_var(--col-time,120px)_var(--col-sev,69px)_var(--col-host,130px)_var(--col-app,130px)_1fr]';

export function logGridCols(aiEnabled: boolean): string {
  return aiEnabled ? LOG_GRID_COLS_WITH_AI : LOG_GRID_COLS_WITHOUT_AI;
}

// Fixed row heights for the virtualized list. The mobile card is 8px of padding, a 20px header line,
// a 32px two-line message, a 16px footer and two 4px gaps; every line has a fixed height so the
// message is never squeezed into a partly visible second line.
export const DESKTOP_LOG_ROW_HEIGHT = 28;
export const MOBILE_LOG_ROW_HEIGHT = 84;

/** DOM id of a row, for the list's aria-activedescendant. */
export function logRowId(logId: number): string {
  return `log-row-${logId}`;
}

// The keyboard cursor's outline, shown only while the log list has focus
const CURSOR_CLASS = ' group-focus/loglist:ring-1 group-focus/loglist:ring-inset group-focus/loglist:ring-accent-400';

/** Background and left border: the alert's log (amber) wins over a selected row (accent). */
function rowStateClass(isSelected: boolean, isFocused: boolean): string {
  if (isFocused) return 'bg-warning-950/50 border-l-warning-400';
  if (isSelected) return 'bg-accent-950/40 border-l-accent-500';
  return 'border-l-transparent';
}

/** Desktop hover: brightens a highlighted row rather than replacing its colour, so it still looks selected. */
function rowHoverClass(isSelected: boolean, isFocused: boolean): string {
  if (isFocused) return 'hover:bg-warning-900/50';
  if (isSelected) return 'hover:bg-accent-900/50';
  // A grey edge, not blue: blue marks a selected row
  return 'hover:bg-raised hover:border-l-line-strongest';
}

export interface LogRowProps {
  log: ProcessedLogEntry;
  index: number;
  isSelected: boolean;
  isMobile: boolean;
  /** Shows the "Explain with AI" row action (a pointer target); off until settings say AI is on. */
  aiEnabled?: boolean;
  /** Marks badges whose severity was rewritten by a severity rule (default on). */
  showSeverityRewriteMarkers?: boolean;
  /** Highlights the row as the log an alert link pointed at (the log that triggered the alert). */
  isFocused?: boolean;
  /** Outlines the row as the list's keyboard cursor (only while the list has focus). */
  isCursor?: boolean;
  style: React.CSSProperties;
  /** Ticks or unticks the row; shiftKey ticks the range from the last ticked row. */
  onSelect: (log: LogEntry, index: number, shiftKey: boolean) => void;
  onClick: (log: LogEntry) => void;
  onDiagnoseAi: (logs: LogEntry[]) => void;
}

export function areLogRowPropsEqual(prevProps: LogRowProps, nextProps: LogRowProps): boolean {
  if (prevProps.log.id !== nextProps.log.id) return false;
  if (prevProps.isSelected !== nextProps.isSelected) return false;
  if (prevProps.index !== nextProps.index) return false;
  if (prevProps.isMobile !== nextProps.isMobile) return false;
  if (Boolean(prevProps.aiEnabled) !== Boolean(nextProps.aiEnabled)) return false;
  if ((prevProps.showSeverityRewriteMarkers ?? true) !== (nextProps.showSeverityRewriteMarkers ?? true)) return false;
  if (Boolean(prevProps.isFocused) !== Boolean(nextProps.isFocused)) return false;
  if (Boolean(prevProps.isCursor) !== Boolean(nextProps.isCursor)) return false;

  if (
    prevProps.style.transform !== nextProps.style.transform ||
    prevProps.style.height !== nextProps.style.height ||
    prevProps.style.top !== nextProps.style.top ||
    prevProps.style.left !== nextProps.style.left ||
    prevProps.style.width !== nextProps.style.width
  ) {
    return false;
  }

  if (prevProps.log !== nextProps.log) {
    if (
      prevProps.log.message !== nextProps.log.message ||
      prevProps.log.severity !== nextProps.log.severity ||
      prevProps.log.sent_severity !== nextProps.log.sent_severity ||
      prevProps.log.app_name !== nextProps.log.app_name ||
      prevProps.log.source_alias !== nextProps.log.source_alias ||
      prevProps.log.host_self_reported !== nextProps.log.host_self_reported ||
      prevProps.log.timestamp !== nextProps.log.timestamp ||
      prevProps.log.received_at !== nextProps.log.received_at ||
      prevProps.log.formattedTimestamp !== nextProps.log.formattedTimestamp ||
      prevProps.log.cleanedMessage !== nextProps.log.cleanedMessage
    ) {
      return false;
    }
  }

  return true;
}

export const LogRowComponent: React.FC<LogRowProps> = ({
  log,
  index,
  isSelected,
  isMobile,
  aiEnabled = false,
  showSeverityRewriteMarkers = true,
  isFocused = false,
  isCursor = false,
  style,
  onSelect,
  onClick,
  onDiagnoseAi,
}) => {
  const displayTimestamp = log.formattedTimestamp;
  const displayMessage = log.cleanedMessage;

  if (isMobile) {
    return (
      <div
        id={logRowId(log.id)}
        role="option"
        aria-selected={isSelected}
        data-index={index}
        data-focused={isFocused || undefined}
        onClick={() => onClick(log)}
        style={style}
        className={`log-row flex flex-col px-3 py-1 border-b border-line border-l-2 cursor-pointer text-[11px] leading-tight space-y-1 ${
          rowStateClass(isSelected, isFocused)
        }${isCursor ? CURSOR_CLASS : ''}`}
      >
        {/* Line 1: Severity Badge + App Name (Host Name) */}
        <div className="flex items-center gap-1.5 min-w-0 h-5 shrink-0">
          <SeverityBadge
            severity={log.severity}
            rewrittenFrom={showSeverityRewriteMarkers ? log.sent_severity : undefined}
          />
          <span className="font-mono text-xs truncate">
            <span className="text-fg font-semibold">{log.app_name}</span>
            <span className="text-fg-muted font-normal ml-1">
              (<HostName name={log.source_alias} selfReported={log.host_self_reported} flat />)
            </span>
          </span>
        </div>

        {/* Line 2: Message Payload (breaks at spaces first and splits only a word longer than the line, 2 lines clamp, always two full lines of height) */}
        <div className="text-fg text-xs font-mono wrap-anywhere line-clamp-2 select-text leading-4 h-8 shrink-0">
          {displayMessage.trim() ? (
            displayMessage
          ) : (
            <span className="italic text-fg-subtle select-none">(empty message)</span>
          )}
        </div>

        {/* Line 3: Timestamp (left) + AI Action (right, only when AI is on) */}
        <div className="flex items-center justify-between h-4 shrink-0 text-[11px] text-fg-muted font-mono">
          <span className="text-[10px] text-fg-muted font-mono shrink-0 select-none">
            {displayTimestamp}
          </span>
          {aiEnabled && (
            // A touch target, 32px tall; the negative margin keeps the 16px footer height unchanged.
            // Not a control: see the desktop row's action below.
            <Tooltip content="Explain with AI">
              <div
                aria-hidden="true"
                onClick={(e) => {
                  e.stopPropagation();
                  onDiagnoseAi([log]);
                }}
                className="text-accent-400 hover:text-accent-300 min-h-8 px-2 -my-2 flex items-center gap-1 shrink-0 cursor-pointer select-none"
              >
                <Sparkles className="w-3 h-3" />
                <span className="text-[10px] font-sans font-medium">AI</span>
              </div>
            </Tooltip>
          )}
        </div>
      </div>
    );
  }

  return (
    <div
      id={logRowId(log.id)}
      role="option"
      aria-selected={isSelected}
      data-index={index}
      data-focused={isFocused || undefined}
      onClick={() => onClick(log)}
      style={style}
      className={`log-row grid ${logGridCols(aiEnabled)} pl-0 pr-3 items-center border-b border-surface border-l-2 transition-colors cursor-pointer text-[11px] leading-tight ${
        rowStateClass(isSelected, isFocused)
      } ${rowHoverClass(isSelected, isFocused)}${isCursor ? CURSOR_CLASS : ''}`}
    >
      {/* Checkbox: a mouse target; keyboard users tick the cursor row with Space, and the row's
          aria-selected tells screen readers */}
      <div
        data-testid="log-row-checkbox"
        aria-hidden="true"
        onClick={(e) => {
          e.stopPropagation();
          onSelect(log, index, e.shiftKey);
        }}
        className="h-full w-full flex items-center justify-center text-fg-subtle hover:text-fg cursor-pointer select-none"
      >
        {isSelected ? (
          <CheckSquare className="w-3.5 h-3.5 text-accent-400" />
        ) : (
          <Square className="w-3.5 h-3.5 opacity-40 hover:opacity-100" />
        )}
      </div>

      {/* Timestamp */}
      <div title={`UTC: ${log.timestamp}\nReceived: ${log.received_at}`}
        className="text-fg-muted truncate pr-2"
      >
        {displayTimestamp}
      </div>

      {/* Severity Badge */}
      <div className="flex items-center">
        <SeverityBadge
          severity={log.severity}
          rewrittenFrom={showSeverityRewriteMarkers ? log.sent_severity : undefined}
        />
      </div>

      {/* Host Alias / IP */}
      <div title={log.host_self_reported ? selfReportedTitle(log.source_alias, [log.source_ip]) : `${log.source_alias} (${log.source_ip})`}
        className="text-fg-soft truncate pr-2"
      >
        <HostName name={log.source_alias} selfReported={log.host_self_reported} flat />
      </div>

      {/* App Name */}
      <div title={log.app_name} className="text-fg-muted truncate pr-2 font-medium">
        {log.app_name}
      </div>

      {/* Raw Text Message without dangerouslySetInnerHTML */}
      <div className="text-fg truncate pr-3 select-text">
        {displayMessage.trim() ? (
          displayMessage
        ) : (
          <span className="italic text-fg-subtle select-none">(empty message)</span>
        )}
      </div>

      {/* Quick Row Actions (AI only, so the column is dropped when AI is off). Like the checkbox, a
          mouse target and not a control: a list option may not contain one. Keyboard and screen reader
          users open the log (Enter) and use "Explain with AI" in its drawer, or tick rows (Space) and
          use the toolbar's AI action. */}
      {aiEnabled && (
        <div className="flex items-center justify-end gap-1 pr-1" onClick={(e) => e.stopPropagation()}>
          <Tooltip content="Explain with AI">
            <div
              aria-hidden="true"
              onClick={() => {
                onDiagnoseAi([log]);
              }}
              className="p-1 text-fg-muted hover:text-accent-400 hover:bg-raised rounded-sm transition cursor-pointer"
            >
              <Sparkles className="w-3 h-3" />
            </div>
          </Tooltip>
        </div>
      )}
    </div>
  );
};

export const LogRow = React.memo(LogRowComponent, areLogRowPropsEqual);

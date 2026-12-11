import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Bookmark, Box, ChartColumn, Clock, Download, MoreHorizontal, Pause, Play, Server, Trash2, X } from 'lucide-react';
import { LogFilterParams, SavedView } from '../../types.ts';
import { SELECT_ALL_LIMIT } from './useLogSelection.ts';
import { Button, buttonClass, IconButton } from '../common/Button.tsx';
import { HostName, selfReportedTitle } from './HostName.tsx';
import { openDialogCount } from '../../utils/dialogStack.ts';
import { Tooltip } from '../common/Tooltip.tsx';

/** The quick filter chips: pinned saved views, then the busiest hosts and apps */
export interface QuickFilterChipsProps {
  /** Saved views pinned to the bar, and the one the filters match */
  pinnedViews: SavedView[];
  activeSavedView: SavedView | null | undefined;
  onApplySavedView: (params: LogFilterParams) => void;
  onResetFilters: () => void;
  hostChips: string[];
  appChips: string[];
  activeHosts: string[];
  activeApps: string[];
  /** Hosts the selected apps leave selectable; other host chips show disabled */
  selectableHosts: Set<string>;
  /** Host names devices reported for themselves, with the addresses that sent each */
  selfReportedHosts?: Record<string, string[]>;
  onToggleHost: (host: string) => void;
  onToggleApp: (app: string) => void;
}

interface StreamToolbarProps extends QuickFilterChipsProps {
  isMobile: boolean;
  bufferSize: number;
  hasSelection: boolean;
  onSelectAll: () => void;
  onDeselectAll: () => void;
  /** True when an end time is set: the live stream is off */
  historicalRange: boolean;
  autoScroll: boolean;
  onToggleAutoScroll: () => void;
  onClearBuffer: () => void;
  /** Opens the Download Logs dialog for the current search (phones have it in the overflow menu). */
  onDownload: () => void;
  /** Whether the volume histogram shows above the list */
  histogramShown: boolean;
  onToggleHistogram: () => void;
  /** One-time first-load callout highlighting the chart button (on phones, HistogramBanner instead) */
  showHistogramCallout?: boolean;
  onDismissHistogramCallout?: () => void;
  /** Console view mode: raw log list or grouped patterns */
  viewMode?: 'logs' | 'patterns';
}

/** The quick filter chips in a strip that scrolls sideways, faded at its right edge */
export const QuickFilterChips: React.FC<QuickFilterChipsProps & { showLabel?: boolean }> = ({
  showLabel = true,
  pinnedViews,
  activeSavedView,
  onApplySavedView,
  onResetFilters,
  hostChips,
  appChips,
  activeHosts,
  activeApps,
  selectableHosts,
  selfReportedHosts = {},
  onToggleHost,
  onToggleApp,
}) => (
  // Without the visible label, the strip is named for screen readers
  <div
    className="relative flex-1 min-w-0 flex items-center overflow-hidden"
    {...(showLabel ? {} : { role: 'group', 'aria-label': 'Quick filters' })}
  >
    <div className="flex items-center gap-1.5 overflow-x-auto py-0.5 pr-8 scrollbar-none [&::-webkit-scrollbar]:hidden max-w-full">
      {/* Left out on phones, where the Filters button before the chips does the labelling */}
      {showLabel && <span className="text-fg-muted font-medium text-[11px] shrink-0">Quick Filters:</span>}
      {/* Pinned saved views first: a click applies the view, as the Views menu does, and a
          click on the active view clears its filters again, like a host or app chip */}
      {pinnedViews.map((view) => {
        const isActive = activeSavedView?.id === view.id;
        return (
          <Tooltip key={`view-${view.id}`} content={isActive ? `Clear saved view ${view.name}` : `Apply saved view ${view.name}`}>
            <button
              type="button"
              data-testid="quick-filter-view"
              onClick={() => (isActive ? onResetFilters() : onApplySavedView(view.query_params))}
              aria-pressed={isActive}
              className={`flex items-center gap-1 px-2 h-6.5 md:h-5.5 rounded text-[11px] border transition cursor-pointer shrink-0 ${
                isActive
                  ? 'bg-accent-950 text-accent-300 border-accent-500 font-semibold'
                  : 'bg-raised text-fg-soft border-line hover:border-line-stronger'
              }`}
            >
              <Bookmark className={`w-3 h-3 text-accent-400 ${isActive ? 'fill-accent-400' : ''}`} aria-hidden="true" />
              <span className="max-w-40 overflow-x-clip text-ellipsis whitespace-nowrap text-trim">{view.name}</span>
            </button>
          </Tooltip>
        );
      })}
      {hostChips.length > 0 && (
        <span className={`flex items-center gap-1 text-fg-muted text-[10px] font-medium uppercase tracking-wide shrink-0 select-none ${pinnedViews.length > 0 ? 'ml-1' : ''}`}>
          <Server className="w-3 h-3" aria-hidden="true" />
          <span>Hosts</span>
        </span>
      )}
      {hostChips.map((src) => {
        const isSelected = activeHosts.includes(src);
        const isDisabled = !isSelected && !selectableHosts.has(src);
        const reportedBy = selfReportedHosts[src];
        return (
          <Tooltip key={src} content={
              isDisabled
                ? `No logs from ${src} for the selected app${activeApps.length > 1 ? 's' : ''}`
                : reportedBy
                ? selfReportedTitle(src, reportedBy)
                : undefined
            }>
            <button
              data-testid="quick-filter-host"
              onClick={() => onToggleHost(src)}
              disabled={isDisabled}
              className={`inline-flex items-center px-2 h-6.5 md:h-5.5 rounded text-[11px] font-mono border transition shrink-0 ${
                isSelected
                  ? 'bg-accent-950 text-accent-300 border-accent-700 font-semibold cursor-pointer'
                  : isDisabled
                  ? 'bg-raised text-fg-soft border-line opacity-40 cursor-not-allowed'
                  : 'bg-raised text-fg-soft border-line hover:border-line-stronger cursor-pointer'
              }`}
            >
              <HostName name={src} selfReported={Boolean(reportedBy)} trimText />
            </button>
          </Tooltip>
        );
      })}
      {appChips.length > 0 && (
        <span className="flex items-center gap-1 text-fg-muted text-[10px] font-medium uppercase tracking-wide shrink-0 select-none ml-1">
          <Box className="w-3 h-3" aria-hidden="true" />
          <span>Apps</span>
        </span>
      )}
      {appChips.map((app) => {
        const isSelected = activeApps.includes(app);
        return (
          <button
            key={app}
            data-testid="quick-filter-app"
            onClick={() => onToggleApp(app)}
            className={`inline-flex items-center px-2 h-6.5 md:h-5.5 rounded text-[11px] font-mono border transition cursor-pointer shrink-0 ${
              isSelected
                ? 'bg-accent-950 text-accent-300 border-accent-700 font-semibold'
                : 'bg-raised text-fg-soft border-line hover:border-line-stronger'
            }`}
          >
            <span className="text-trim">{app}</span>
          </button>
        );
      })}
    </div>
    {/* Fade overlay on the right edge of quick filters */}
    <div className="pointer-events-none absolute right-0 top-0 bottom-0 w-8 bg-linear-to-r from-transparent to-surface z-10" />
  </div>
);

/**
 * The one-time "New: Log volume chart" notice on phones: a slim band above the log list. A callout
 * floating under the chart button would cover the first log row there, so a tap on it hit the callout.
 */
export const HistogramBanner: React.FC<{ onShowChart: () => void; onDismiss: () => void }> = ({
  onShowChart,
  onDismiss,
}) => (
  <div
    role="region"
    aria-label="New: Log volume chart"
    data-testid="histogram-callout"
    className="bg-surface px-3 py-0.5 border-b border-line flex items-center gap-2 text-xs"
  >
    <ChartColumn className="w-3.5 h-3.5 text-accent-400 shrink-0" aria-hidden="true" />
    <span className="font-semibold text-fg-strong truncate">New: Log volume chart</span>
    <Button variant="soft" size="sm" onClick={onShowChart} className="shrink-0">
      Show chart
    </Button>
    <IconButton label="Dismiss new chart notice" size="sm" onClick={onDismiss} className="ml-auto">
      <X className="w-3.5 h-3.5" />
    </IconButton>
  </div>
);

/**
 * Quick filter chips and stream controls: a band under the search bar on desktop, and on phones the
 * search bar's second line after Filters. The phone line holds no count or Reset (the search bar puts
 * them on a row of their own while filters are set), so the chips keep their room and never move.
 */
export const StreamToolbar: React.FC<StreamToolbarProps> = ({
  isMobile,
  bufferSize,
  hasSelection,
  onSelectAll,
  onDeselectAll,
  historicalRange,
  autoScroll,
  onToggleAutoScroll,
  onClearBuffer,
  onDownload,
  histogramShown,
  onToggleHistogram,
  showHistogramCallout = false,
  onDismissHistogramCallout,
  viewMode = 'logs',
  ...chipProps
}) => {
  const chartBtnRef = useRef<HTMLButtonElement>(null);
  const overflowBtnRef = useRef<HTMLButtonElement>(null);
  const overflowMenuRef = useRef<HTMLDivElement>(null);
  const [overflowOpen, setOverflowOpen] = useState(false);
  const [overflowPos, setOverflowPos] = useState<{ top: number; right: number } | null>(null);
  const [calloutPos, setCalloutPos] = useState<{ top: number; right: number; arrowRight: number } | null>(null);
  const calloutVisible = showHistogramCallout && !histogramShown;
  // Phones show the notice as a band above the list (HistogramBanner), not floating over it
  const floatingCallout = calloutVisible && !isMobile;

  useEffect(() => {
    if (!isMobile || viewMode !== 'logs') setOverflowOpen(false);
  }, [isMobile, viewMode]);

  useLayoutEffect(() => {
    if (!overflowOpen) {
      setOverflowPos(null);
      return;
    }
    const updatePosition = () => {
      const btn = overflowBtnRef.current;
      if (!btn) return;
      const rect = btn.getBoundingClientRect();
      setOverflowPos({
        top: rect.bottom + 6,
        right: Math.max(8, window.innerWidth - rect.right),
      });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [overflowOpen]);

  useEffect(() => {
    if (!overflowOpen || !overflowPos) return;
    const firstItem = overflowMenuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]');
    firstItem?.focus();
  }, [overflowOpen, overflowPos]);

  useEffect(() => {
    if (!overflowOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node;
      if (overflowBtnRef.current?.contains(target) || overflowMenuRef.current?.contains(target)) return;
      setOverflowOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        setOverflowOpen(false);
        overflowBtnRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKeyDown, true);
    };
  }, [overflowOpen]);

  const handleOverflowKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      setOverflowOpen(false);
      overflowBtnRef.current?.focus();
      return;
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const items = overflowMenuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]');
    if (!items || items.length === 0) return;
    e.preventDefault();
    const list = Array.from(items);
    const currentIndex = list.indexOf(document.activeElement as HTMLButtonElement);
    const nextIndex = e.key === 'ArrowDown'
      ? (currentIndex + 1) % list.length
      : (currentIndex - 1 + list.length) % list.length;
    list[nextIndex].focus();
  };

  useLayoutEffect(() => {
    if (!floatingCallout) {
      setCalloutPos(null);
      return;
    }
    const updatePosition = () => {
      const btn = chartBtnRef.current;
      if (!btn) return;
      const rect = btn.getBoundingClientRect();
      const rightEdge = Math.max(12, window.innerWidth - rect.right);
      const btnCenterFromRight = window.innerWidth - (rect.left + rect.width / 2);
      const arrowRight = Math.max(12, Math.min(200, btnCenterFromRight - rightEdge - 5));
      setCalloutPos({ top: rect.bottom + 8, right: rightEdge, arrowRight });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(updatePosition);
      ro.observe(document.documentElement);
    }
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
      ro?.disconnect();
    };
  }, [floatingCallout]);

  useEffect(() => {
    if (!calloutVisible || !onDismissHistogramCallout) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented && openDialogCount() === 0) {
        onDismissHistogramCallout();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [calloutVisible, onDismissHistogramCallout]);

  return (
  <>
    {/* Left: the quick filters (on phones without their label, which Filters before them stands for) */}
    <QuickFilterChips showLabel={!isMobile} {...chipProps} />

    {/* Right: Stream State Controls (Logs view only) */}
    {viewMode === 'logs' && (
    <div className={`flex items-center ${isMobile ? 'gap-1.5' : 'gap-2.5'} shrink-0 ml-auto bg-surface relative z-20 pl-1`}>
      {/* md, not sm: below 768px the table becomes cards, which have no multi-select */}
      <div data-testid="select-all-group" className="hidden md:flex items-center gap-1.5 border-r border-line pr-3 mr-1">
        <Tooltip content={bufferSize > SELECT_ALL_LIMIT ? `Select all logs in buffer (capped at ${SELECT_ALL_LIMIT})` : 'Select all logs in buffer'}>
          <button
            onClick={onSelectAll}
            disabled={bufferSize === 0}
            className={buttonClass('secondary', 'sm')}
          >
            Select All
          </button>
        </Tooltip>
        {hasSelection && (
          <Tooltip content="Deselect all selected logs">
            <button
              onClick={onDeselectAll}
              className={buttonClass('secondary', 'sm')}
            >
              Deselect All
            </button>
          </Tooltip>
        )}
      </div>

      {!isMobile && (
        <span className="font-mono text-fg-muted text-[11px]">
          Screen Buffer: <span className="text-fg">{bufferSize.toLocaleString()}</span> lines
        </span>
      )}

      {historicalRange ? (
        <Tooltip content="A historical end-time (To) is set. Live stream is paused to preserve historical boundaries.">
          <span
            className={`flex items-center ${isMobile ? 'gap-1 px-1.5 py-1' : 'gap-1.5 px-2.5 py-1'} rounded-sm text-xs font-medium bg-warning-950/50 text-warning-300 border border-warning-800/70 font-mono select-none`}
          >
            <Clock className="w-3.5 h-3.5 text-warning-400" aria-hidden="true" />
            <span>{isMobile ? 'History' : 'Historical Range (Stream Paused)'}</span>
          </span>
        </Tooltip>
      ) : isMobile ? (
        <Tooltip content={autoScroll ? 'Auto-scroll is on: click to pause' : 'Paused: click to resume auto-scroll'}>
          <button
            type="button"
            onClick={onToggleAutoScroll}
            aria-pressed={autoScroll}
            aria-label={autoScroll ? 'Pause auto-scroll' : 'Resume auto-scroll'}
            className={`flex items-center px-1.5 py-1 rounded text-xs font-medium border transition cursor-pointer ${
              autoScroll
                ? 'bg-raised text-success-400 border-success-900/60 hover:bg-raised-strong'
                : 'bg-warning-950/60 text-warning-300 border-warning-800 hover:bg-warning-900/60'
            }`}
          >
            <span className="flex items-center h-4">
              {autoScroll ? <Pause className="w-3.5 h-3.5" aria-hidden="true" /> : <Play className="w-3.5 h-3.5" aria-hidden="true" />}
            </span>
          </button>
        </Tooltip>
      ) : (
        <Tooltip content={autoScroll ? 'Auto-scroll is on: click to pause' : 'Paused: click to resume auto-scroll'}>
          <button
            type="button"
            onClick={onToggleAutoScroll}
            className={`flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium border transition cursor-pointer ${
              autoScroll
                ? 'bg-raised text-success-400 border-success-900/60 hover:bg-raised-strong'
                : 'bg-warning-950/60 text-warning-300 border-warning-800 hover:bg-warning-900/60'
            }`}
          >
            {autoScroll ? <Pause className="w-3.5 h-3.5" aria-hidden="true" /> : <Play className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{autoScroll ? 'Auto-Scroll ON' : 'Paused'}</span>
          </button>
        </Tooltip>
      )}

      {/* Sized as the auto-scroll button beside it (not IconButton, whose phone tap size is taller) */}
      <Tooltip content={histogramShown ? 'Hide the log volume chart' : 'Show the log volume chart'}>
        <button
          ref={chartBtnRef}
          type="button"
          onClick={onToggleHistogram}
          aria-pressed={histogramShown}
          aria-label={histogramShown ? 'Hide the log volume chart' : 'Show the log volume chart'}
          className={`relative flex items-center px-1.5 py-1 rounded text-xs border transition cursor-pointer ${
            histogramShown
              ? 'bg-raised text-accent-400 border-accent-800 hover:bg-raised-strong'
              : calloutVisible
                ? 'bg-accent-950/70 text-accent-300 border-accent-500 hover:bg-accent-950'
                : 'text-fg-muted border-line hover:text-fg hover:bg-raised'
          }`}
        >
          {/* A line box as tall as the auto-scroll button's text, around the icon */}
          <span className="flex items-center h-4">
            <ChartColumn className="w-3.5 h-3.5" />
          </span>
        </button>
      </Tooltip>

      {floatingCallout && calloutPos && createPortal(
        <div
          role="region"
          aria-label="New: Log volume chart"
          data-testid="histogram-callout"
          style={{ top: calloutPos.top, right: calloutPos.right }}
          className="fixed z-40 w-60 rounded-lg border border-accent-600/80 bg-surface p-2.5 text-left shadow-lg"
        >
          <div
            aria-hidden="true"
            style={{ right: calloutPos.arrowRight }}
            className="absolute -top-1.5 size-2.5 rotate-45 border-l border-t border-accent-600/80 bg-surface"
          />
          <div className="flex items-start justify-between gap-2">
            <div className="space-y-1 text-xs">
              <div className="font-semibold text-fg-strong">New: Log volume chart</div>
              <p className="text-[11px] leading-snug text-fg-muted">
                See log counts by severity over time and click any bar to zoom in.
              </p>
              <button
                type="button"
                onClick={onToggleHistogram}
                className="text-[11px] font-medium text-accent-300 hover:text-accent-200 underline cursor-pointer focus-visible:outline-2 focus-visible:outline-accent-500"
              >
                Show chart
              </button>
            </div>
            {onDismissHistogramCallout && (
              <button
                type="button"
                onClick={onDismissHistogramCallout}
                aria-label="Dismiss new chart notice"
                className="shrink-0 rounded-sm p-0.5 text-fg-muted hover:text-fg hover:bg-raised cursor-pointer focus-visible:outline-2 focus-visible:outline-accent-500"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        </div>,
        document.body,
      )}

      {/* Phones: secondary stream actions live in a compact overflow menu */}
      {isMobile && (
        <Tooltip content="More stream actions">
          <button
            ref={overflowBtnRef}
            type="button"
            data-testid="mobile-stream-overflow"
            onClick={() => setOverflowOpen((open) => !open)}
            onKeyDown={(e) => {
              if (e.key === 'ArrowDown' && !overflowOpen) {
                e.preventDefault();
                setOverflowOpen(true);
              }
            }}
            aria-haspopup="menu"
            aria-expanded={overflowOpen}
            aria-label="More stream actions"
            className={`flex items-center px-1.5 py-1 rounded text-xs border transition cursor-pointer ${
              overflowOpen
                ? 'bg-raised text-accent-400 border-accent-800'
                : 'text-fg-muted border-line hover:text-fg hover:bg-raised'
            }`}
          >
            <span className="flex items-center h-4">
              <MoreHorizontal className="w-3.5 h-3.5" aria-hidden="true" />
            </span>
          </button>
        </Tooltip>
      )}

      {isMobile && overflowOpen && overflowPos && createPortal(
        <>
          <div
            aria-hidden="true"
            data-no-pull-refresh
            className="fixed inset-0 z-40"
            onClick={() => {
              setOverflowOpen(false);
              overflowBtnRef.current?.focus();
            }}
          />
          <div
            ref={overflowMenuRef}
            role="menu"
            aria-label="Stream actions"
            data-testid="mobile-stream-overflow-menu"
            data-no-pull-refresh
            onKeyDown={handleOverflowKeyDown}
            style={{ top: overflowPos.top, right: overflowPos.right }}
            className="fixed z-50 min-w-48 rounded-md border border-line bg-surface shadow-xl py-1 text-xs font-sans select-none"
          >
            <div
              data-testid="mobile-overflow-buffer"
              className="px-3 py-1.5 font-mono text-[11px] text-fg-muted border-b border-line-subtle"
            >
              Screen Buffer: <span className="text-fg">{bufferSize.toLocaleString()}</span> {bufferSize === 1 ? 'line' : 'lines'}
            </div>
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setOverflowOpen(false);
                overflowBtnRef.current?.focus();
                onDownload();
              }}
              className="w-full flex items-center gap-2 px-3 py-2 text-left text-fg-soft hover:bg-raised hover:text-fg-max cursor-pointer focus-visible:outline-hidden focus-visible:bg-raised"
            >
              <Download className="w-3.5 h-3.5 text-fg-muted shrink-0" aria-hidden="true" />
              <span>Download logs</span>
            </button>
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setOverflowOpen(false);
                overflowBtnRef.current?.focus();
                onClearBuffer();
              }}
              className="w-full flex items-center gap-2 px-3 py-2 text-left text-fg-soft hover:bg-raised hover:text-danger-400 cursor-pointer focus-visible:outline-hidden focus-visible:bg-raised"
            >
              <Trash2 className="w-3.5 h-3.5 text-fg-muted shrink-0" aria-hidden="true" />
              <span>Clear screen buffer</span>
            </button>
          </div>
        </>,
        document.body,
      )}

      {/* Desktop: Download and Clear screen buffer buttons */}
      {!isMobile && (
        <IconButton label="Download logs of this search" size="sm" onClick={onDownload}>
          <Download className="w-3.5 h-3.5" />
        </IconButton>
      )}
      {!isMobile && (
        <Tooltip content="Clear screen buffer (clears browser view only; does not delete logs from disk)">
          <button
            onClick={onClearBuffer}
            aria-label="Clear screen buffer (clears browser view only; does not delete logs from disk)"
            className="p-1 text-fg-muted hover:text-danger-400 hover:bg-raised rounded-sm transition cursor-pointer"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </Tooltip>
      )}
    </div>
    )}
  </>
  );
};

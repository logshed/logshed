import React, { useEffect, useRef, useState, useCallback, useMemo } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { CheckSquare, Square, ArrowUp, RefreshCw, AlertCircle, Layers, X } from 'lucide-react';
import { DockerEndpoint, DropRule, LogEntry, LogFacetsResponse, LogFilterParams, NotificationChannel, PatternDetailResponse, PatternSummary, SeverityRule } from '../../types.ts';
import { fetchPatternDetail, templateToDropRule } from '../../api/patterns.ts';
import { ApiError } from '../../api/client.ts';
import { LogSearchBar } from './LogSearchBar.tsx';
import { useSavedViews, findActiveView } from './useSavedViews.ts';
import { deleteLogs } from '../../api/logs.ts';
import { getAuthStatus } from '../../api/auth.ts';
import { fetchSettings, getCachedServerTimezone } from '../../api/settings.ts';
import { useMediaQuery } from '../../utils/hooks.ts';
import { dropRuleMessage, stripAnsi } from '../../utils/formatters.ts';
import { PullTouchHandlers } from '../../utils/usePullToRefresh.ts';
import { ProcessedLogEntry, prepareLogEntry } from '../../utils/logEntry.ts';
import { CompiledSearchQuery, compileSearchQuery, matchesSearchQuery } from '../../utils/searchQuery.ts';
import {
  appFilterList,
  DEFAULT_PATTERN_SORT,
  hasActiveLogFilters,
  hostFilterList,
  parseFiltersFromUrl,
  parseFocusLogIdFromUrl,
  parsePatternSortFromUrl,
  parseViewModeFromUrl,
  PatternSortChoice,
  removeFocusFromUrl,
  renameFilterHosts,
  syncFiltersToUrl,
  toggleListValue,
  withApps,
  withHostAppLists,
  withHosts,
} from '../../utils/filters.ts';
import {
  LogRow,
  logGridCols,
  logRowId,
  DESKTOP_LOG_ROW_HEIGHT,
  MOBILE_LOG_ROW_HEIGHT,
} from './LogRow.tsx';
import { alertRulePrefillFromLog } from '../../utils/alertRulePrefill.ts';
import { severityRulePrefillFromLog, type SeverityRulePrefill } from '../../utils/severityRulePrefill.ts';
import { fetchSeverityRules } from '../../api/severityRules.ts';
import { fetchNotificationChannels } from '../../api/notifications.ts';
import { providerNeedsApiKey } from '../../utils/aiProviders.ts';
import { HostAliasFormModal, HostAliasFormValues } from '../aliases/HostAliasFormModal.tsx';
import { DeletedDockerHost, DeletedDockerHostNotice } from '../settings/DeletedDockerHostNotice.tsx';
import type { AlertRulePrefill } from '../alerts/AlertRuleModal.tsx';
import { SCROLLBACK_BUFFER_SIZE, useLogBuffer } from './useLogBuffer.ts';
import { SELECT_ALL_LIMIT, useLogSelection } from './useLogSelection.ts';
import { SourcesChange, useSourcesConfig } from './useSourcesConfig.ts';
import { useLogFacets } from './useLogFacets.ts';
import { useQuickFilterChips } from './useQuickFilterChips.ts';
import { HistogramBanner, QuickFilterChipsProps, StreamToolbar } from './StreamToolbar.tsx';
import { SelectionActionBar } from './SelectionActionBar.tsx';
import { DeleteSelectedDialog } from './DeleteSelectedDialog.tsx';
import type { DownloadScope } from './DownloadLogsDialog.tsx';
import { ColumnResizeHandle } from './ColumnResizeHandle.tsx';
import { ResizableColumn, useColumnWidths } from './useColumnWidths.ts';
import { readBrowserPref, writeBrowserPref } from '../../utils/browserPrefs.ts';

import { Button } from '../common/Button.tsx';
import { ConsoleEmptyKind, ConsoleEmptyState } from './ConsoleEmptyState.tsx';
import { StreamLoadNote } from './StreamLoadNote.tsx';
import { useSkippedNote } from './useSkippedNote.ts';
import { useNearLimit } from '../../utils/nearLimit.ts';
import { fetchAliases, hostOfAddress, saveAlias } from '../../api/aliases.ts';
import { useAlias } from '../../context/AliasContext.tsx';
import { Tooltip } from '../common/Tooltip.tsx';

// Whether the volume histogram shows, remembered by this browser
const HISTOGRAM_PREF = 'console.histogram.v1';
// Whether the one-time first-load callout for the log volume chart has been seen
export const HISTOGRAM_HINT_SEEN_PREF = 'console.histogram.hintSeen.v1';

// Loaded on first use, not with the Console
const CreateDropRuleModal = React.lazy(() =>
  import('../alerts/CreateDropRuleModal.tsx').then((m) => ({ default: m.CreateDropRuleModal }))
);
const AlertRuleModal = React.lazy(() =>
  import('../alerts/AlertRuleModal.tsx').then((m) => ({ default: m.AlertRuleModal }))
);
const SeverityRuleModal = React.lazy(() =>
  import('../alerts/SeverityRuleModal.tsx').then((m) => ({ default: m.SeverityRuleModal }))
);
const DockerHostFormModal = React.lazy(() =>
  import('../settings/DockerHostFormModal.tsx').then((m) => ({ default: m.DockerHostFormModal }))
);
const VolumeHistogram = React.lazy(() =>
  import('./VolumeHistogram.tsx').then((m) => ({ default: m.VolumeHistogram }))
);
const LogDetailModal = React.lazy(() =>
  import('./LogDetailModal.tsx').then((m) => ({ default: m.LogDetailModal }))
);
const DownloadLogsDialog = React.lazy(() =>
  import('./DownloadLogsDialog.tsx').then((m) => ({ default: m.DownloadLogsDialog }))
);
const PatternsView = React.lazy(() =>
  import('./PatternsView.tsx').then((m) => ({ default: m.PatternsView }))
);

/**
 * A dialog the log drawer opened on top of itself (the drop rule dialog has its own state). A new
 * key starts a form afresh; the deleted Docker host notice hands over to the alias or Docker form.
 */
type DrawerDialog =
  | { kind: 'alias'; key: number; initial: HostAliasFormValues; initialError?: string }
  | { kind: 'docker'; key: number; host: DockerEndpoint | null; initialAddHost?: { name: string; source_alias: string; url: string } }
  | { kind: 'deleted-docker'; key: number; host: DeletedDockerHost }
  | { kind: 'alert'; key: number; prefill: AlertRulePrefill; channels: NotificationChannel[] }
  | { kind: 'severity'; key: number; prefill: SeverityRulePrefill; rule: SeverityRule | null };
// One of the dialogs above, before openDrawerDialog gives it its key
type DrawerDialogRequest = DrawerDialog extends infer D ? (D extends DrawerDialog ? Omit<D, 'key'> : never) : never;

interface LiveLogStreamProps {
  onDiagnoseAi: (selectedLogs: LogEntry[]) => void;
  /** Opens Settings on the Sources tab (used by the first-run card). */
  onOpenSourcesSettings?: () => void;
  clearSelectionSignal?: number;
  resetSignal?: number;
  pullTouchHandlers?: PullTouchHandlers;
}

// Pages of older logs loaded at most while looking for a focused log (500 logs each)
const MAX_FOCUS_PAGES = 10;
// How long a background tab keeps the live SSE stream open before pausing it: avoids
// filling the browser/proxy flow-control window or stalling HTTP/2 refreshes after idle
export const SSE_HIDDEN_PAUSE_MS = 30_000;
// The server sends a ping event every 15 s on a quiet stream. Nothing at all for this long, while
// the page is visible, means the connection died without an error (seen on an iPhone over HTTP/3
// after a lock), so the stream reconnects. Checked every STREAM_SILENCE_CHECK_MS.
export const STREAM_SILENCE_RECONNECT_MS = 40_000;
const STREAM_SILENCE_CHECK_MS = 5_000;

const EMPTY_SELECTED_LOGS: ProcessedLogEntry[] = [];

export const LiveLogStream: React.FC<LiveLogStreamProps> = ({
  onDiagnoseAi,
  onOpenSourcesSettings,
  clearSelectionSignal,
  resetSignal,
  pullTouchHandlers,
}) => {
  // Host and app filters are lists only (utils/filters.ts); withHostAppLists converts any others
  const [filters, setFilters] = useState<LogFilterParams>(() => parseFiltersFromUrl());
  // The log an alert link points at: scrolled into view and highlighted once, cleared when the filters change
  const [focusLogId, setFocusLogId] = useState<number | null>(() => parseFocusLogIdFromUrl());
  const initialFiltersKeyRef = useRef<string>(JSON.stringify(filters));
  const focusScrolledRef = useRef<boolean>(false);
  const focusPagesLoadedRef = useRef<number>(0);
  const [activeLogDetail, setActiveLogDetail] = useState<LogEntry | null>(null);
  const [dropRuleTargetLog, setDropRuleTargetLog] = useState<LogEntry | null>(null);
  const [dropRuleTargetPattern, setDropRuleTargetPattern] = useState<PatternSummary | null>(null);
  // The rule a pattern already has, opened from its Edit rule button
  const [dropRuleToEdit, setDropRuleToEdit] = useState<DropRule | null>(null);
  const [dropRulesVersion, setDropRulesVersion] = useState(0);
  // The 24-hour count of the pattern a drop rule is being made from, beside the dialog's stored-log check
  const [dropPatternCount, setDropPatternCount] = useState<{ id: number; count: number } | null>(null);
  // The pattern the rule is made from: an old pattern's newer one, since the old one gets no new logs
  const dropPatternSource = dropRuleTargetPattern ? (dropRuleTargetPattern.newer_pattern ?? dropRuleTargetPattern) : null;
  const dropPatternRule = useMemo(
    () => (dropPatternSource ? templateToDropRule(dropPatternSource.template, dropPatternSource.sample_message) : null),
    [dropPatternSource],
  );
  useEffect(() => {
    if (!dropPatternSource) return;
    const controller = new AbortController();
    const id = dropPatternSource.id;
    fetchPatternDetail(id, { signal: controller.signal })
      .then((detail) => {
        if (!controller.signal.aborted) setDropPatternCount({ id, count: detail.last_24h_count });
      })
      .catch(() => {});
    return () => controller.abort();
  }, [dropPatternSource]);
  const [viewMode, setViewMode] = useState<'logs' | 'patterns'>(() => parseViewModeFromUrl());
  const [patternSort, setPatternSort] = useState<PatternSortChoice>(() => parsePatternSortFromUrl());
  // The banner's pattern: from the list when clicked, which has no 24-hour count
  const [activePattern, setActivePattern] = useState<Omit<PatternDetailResponse, 'last_24h_count'> | null>(null);
  // The pattern id the server no longer has (a link to a pattern pruned or mined again)
  const [missingPatternId, setMissingPatternId] = useState<number | null>(null);
  const hasPatternFilter = filters.pattern_id !== undefined && filters.pattern_id !== null;
  // A pattern's chart counts the miner's figures, which a text search (read against log lines) cannot narrow
  const patternChartBlocked = hasPatternFilter && !!filters.query?.trim();
  // The other dialogs the drawer opens on top of itself
  const [drawerDialog, setDrawerDialog] = useState<DrawerDialog | null>(null);
  const drawerDialogKeyRef = useRef(0);
  // The log the drawer shows now, for actions that read something first: by the time the read
  // returns, the drawer may have moved to another log or closed, and then the dialog is not opened
  const drawerLogIdRef = useRef<number | null>(null);
  drawerLogIdRef.current = activeLogDetail?.id ?? null;
  const drawerReadPendingRef = useRef(false);
  const afterDrawerRead = useCallback(async <T,>(read: () => Promise<T>, open: (result: T) => void) => {
    if (drawerReadPendingRef.current) return;
    const logId = drawerLogIdRef.current;
    drawerReadPendingRef.current = true;
    try {
      const result = await read();
      if (drawerLogIdRef.current === logId) open(result);
    } finally {
      drawerReadPendingRef.current = false;
    }
  }, []);
  const openDrawerDialog = useCallback((dialog: DrawerDialogRequest) => {
    drawerDialogKeyRef.current += 1;
    setDrawerDialog({ ...dialog, key: drawerDialogKeyRef.current } as DrawerDialog);
  }, []);
  const [showDeleteSelectedConfirm, setShowDeleteSelectedConfirm] = useState<boolean>(false);
  const [streamDisconnected, setStreamDisconnected] = useState<boolean>(false);
  const { skipped: skippedCount, noteSkipped, reset: resetSkipped } = useSkippedNote();
  const nearLimit = useNearLimit();
  const [streamReconnectNonce, setStreamReconnectNonce] = useState<number>(0);
  const [serverTimezone, setServerTimezone] = useState<string>(() => getCachedServerTimezone() || '');
  // Off until settings load, so users who never turned AI on do not see AI buttons flash in
  const [aiEnabled, setAiEnabled] = useState<boolean>(false);
  const [aiConfigured, setAiConfigured] = useState<boolean>(false);
  const [showSeverityRewriteMarkers, setShowSeverityRewriteMarkers] = useState<boolean>(true);
  // Desktop column widths: CSS variables on the table box, remembered by this browser
  const tableRef = useRef<HTMLDivElement>(null);
  const columns = useColumnWidths(tableRef, aiEnabled);
  // The listening port from settings, for the first-run card; undefined until settings load
  const [syslogPort, setSyslogPort] = useState<number | undefined>(undefined);
  const [syslogTlsPort, setSyslogTlsPort] = useState<number | null>(null);
  // Whether the database holds any logs: null until the facets arrive, true once any log is seen.
  // It picks the empty-state text: "Waiting for new logs..." or the first-run card.
  const [databaseHasLogs, setDatabaseHasLogs] = useState<boolean | null>(null);
  // Set when the Quick Filter chips should be ranked again from the next list (new results, cleared buffer)
  const chipRerankRef = useRef<boolean>(true);

  useEffect(() => {
    fetchSettings()
      .then((s) => {
        if (s.server_timezone) setServerTimezone(s.server_timezone);
        setAiEnabled(s.ai_enabled);
        setShowSeverityRewriteMarkers(s.show_severity_rewrite_markers ?? true);
        // The alert rule dialog's AI enrichment needs a usable provider, as on the Rules page
        setAiConfigured(Boolean(s.ai_enabled && (s.has_ai_api_key || !providerNeedsApiKey(s.ai_provider))));
        if (s.syslog_port) setSyslogPort(s.syslog_port);
        setSyslogTlsPort(s.syslog_tls_port ?? null);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    syncFiltersToUrl(filters, viewMode, patternSort);
  }, [filters, viewMode, patternSort]);

  useEffect(() => {
    if (focusLogId === null || JSON.stringify(filters) === initialFiltersKeyRef.current) return;
    setFocusLogId(null);
    removeFocusFromUrl();
  }, [filters, focusLogId]);

  const activeSources = useMemo(() => hostFilterList(filters), [filters]);
  const activeApps = useMemo(() => appFilterList(filters), [filters]);

  const isMobile = useMediaQuery('(max-width: 767px)');

  // The list as last rendered, shared by the buffer and the selection's Shift-click ranges
  const logsRef = useRef<ProcessedLogEntry[]>([]);
  const selection = useLogSelection(logsRef, clearSelectionSignal);
  const { shiftAnchor, clearAnchor } = selection;
  const selectionAnchor = useMemo(() => ({ shift: shiftAnchor, clear: clearAnchor }), [shiftAnchor, clearAnchor]);

  const { bumpAliasVersion } = useAlias();
  // The handlers below run after the aliases or facets load, by when buffer and facets (declared
  // further down, because they need the aliases) exist
  const sources = useSourcesConfig({
    onLoaded: (aliases, dockerAliases) => buffer.reapplyRowAliases(aliases, dockerAliases),
    onChanged: (change: SourcesChange) => {
      buffer.remapRows(change.remapRow);
      // The drawer holds its own copy of the log: rename it too, so it shows the saved name at once
      setActiveLogDetail((prev) => (prev ? change.remapRow(prev as ProcessedLogEntry) : prev));
      facets.applySourcesChange(change);
      // Keep the host filter on a renamed or removed alias
      setFilters((prev) => renameFilterHosts(prev, change.hostReplacements));
    },
  });

  const handleFacetsLoaded = (facets: LogFacetsResponse) => {
    const dockerAliases = sources.applyFormerDockerAliases(facets.former_docker_aliases ?? []);
    buffer.restoreRowDockerAliases(dockerAliases);
    // Only the apps come from stored rows alone: the hosts include configured syslog aliases and
    // Docker hosts (the Primary Docker host always exists), so they say nothing about stored logs
    const hasStoredApps = (facets.apps?.length ?? 0) > 0;
    setDatabaseHasLogs((prev) => prev === true || hasStoredApps);
  };

  const facets = useLogFacets({
    aliases: sources.aliases,
    aliasesRef: sources.aliasesRef,
    dockerAliasesRef: sources.dockerAliasesRef,
    activeHosts: activeSources,
    activeApps,
    onLoaded: handleFacetsLoaded,
  });

  const handleFirstPage = useCallback((page: { total: number; logs: LogEntry[] }, pageFilters: LogFilterParams) => {
    // An unfiltered page counts every stored row, so its total says whether the database has logs
    if (!hasActiveLogFilters(pageFilters)) {
      setDatabaseHasLogs((prev) => prev === true || page.total > 0 || page.logs.length > 0);
    }
    // New results for new filters: rank the Quick Filter chips again from them
    chipRerankRef.current = true;
  }, []);

  const buffer = useLogBuffer({
    filters,
    serverTimezone,
    isMobile,
    logsRef,
    aliasesRef: sources.aliasesRef,
    dockerAliasesRef: sources.dockerAliasesRef,
    selectionAnchor,
    onLogsReceived: facets.addLogs,
    onFirstPage: handleFirstPage,
  });
  const {
    logs,
    autoScroll,
    setAutoScroll,
    missedLogsCount,
    setMissedLogsCount,
    isLoadingHistory,
    isLoadingMore,
    hasMoreLogs,
    loadMoreLogs,
    patternScanned,
    parentRef,
    isAutoScrollRef,
    isTouchingRef,
    isLoadingMoreRef,
    queueLiveLog,
    dropQueuedLiveLogs,
    endResumingToTop,
  } = buffer;

  useEffect(() => {
    if (logs.length > 0) setDatabaseHasLogs(true);
  }, [logs]);

  // Search query split once per change, then matched against every incoming live log
  const compiledQueryRef = useRef<CompiledSearchQuery>(compileSearchQuery(filters.query));

  useEffect(() => {
    compiledQueryRef.current = compileSearchQuery(filters.query);
  }, [filters.query]);

  // Time ranges saved before each chart zoom, so Zoom out steps back without resetting other filters
  const [zoomHistory, setZoomHistory] = useState<Array<{ from?: string; to?: string }>>([]);
  const zoomHistoryRef = useRef(zoomHistory);
  zoomHistoryRef.current = zoomHistory;
  const filtersRef = useRef(filters);
  filtersRef.current = filters;

  const { applyFiltersNow } = buffer;
  const handleApplySavedView = useCallback((newParams: LogFilterParams) => {
    // The filter effect is the only loader, so a saved view fetches once
    applyFiltersNow();
    setZoomHistory([]);
    setFilters(withHostAppLists(newParams));
  }, [applyFiltersNow]);

  const handleFilterChange = useCallback((next: LogFilterParams) => {
    if (next.from !== filtersRef.current.from || next.to !== filtersRef.current.to) {
      setZoomHistory([]);
    }
    setFilters(withHostAppLists(next));
  }, []);

  // The volume histogram, shown or hidden as this browser last left it
  const [histogramShown, setHistogramShown] = useState<boolean>(
    () => readBrowserPref(HISTOGRAM_PREF, (v) => (typeof v === 'boolean' ? v : null)) ?? false,
  );
  // One-time callout on first load when the chart has never been toggled or dismissed in this browser
  const [showHistogramCallout, setShowHistogramCallout] = useState<boolean>(() => {
    const savedShown = readBrowserPref(HISTOGRAM_PREF, (v) => (typeof v === 'boolean' ? v : null));
    const seen = readBrowserPref(HISTOGRAM_HINT_SEEN_PREF, (v) => (typeof v === 'boolean' ? v : null));
    return savedShown === null && seen !== true;
  });
  const chartButtonRef = useRef<HTMLButtonElement>(null);
  // The notice goes away with the button just pressed in it, which would drop the focus to the page
  const keepFocusFromHistogramCallout = useCallback(() => {
    if (document.activeElement?.closest('[data-testid="histogram-callout"]')) chartButtonRef.current?.focus();
  }, []);
  const dismissHistogramCallout = useCallback(() => {
    keepFocusFromHistogramCallout();
    setShowHistogramCallout(false);
    writeBrowserPref(HISTOGRAM_HINT_SEEN_PREF, true);
  }, [keepFocusFromHistogramCallout]);
  const toggleHistogram = useCallback(() => {
    keepFocusFromHistogramCallout();
    setShowHistogramCallout(false);
    writeBrowserPref(HISTOGRAM_HINT_SEEN_PREF, true);
    setHistogramShown((shown) => {
      writeBrowserPref(HISTOGRAM_PREF, !shown);
      return !shown;
    });
  }, [keepFocusFromHistogramCallout]);
  // A click on a bar zooms to its span as a new browser history entry (the filters otherwise
  // replace the current one), so Back and Zoom out both return to the range before the zoom
  const zoomToRange = useCallback(
    (from: string, to: string) => {
      // Already showing that range (a second click on a bar of the zoomed chart): no history entry
      if (filters.from === from && filters.to === to) return;
      try {
        window.history.pushState(null, '', window.location.pathname + window.location.search);
      } catch {
        // No history entry: the zoom still applies
      }
      setZoomHistory((prev) => [...prev, { from: filters.from, to: filters.to }]);
      setFilters(withHostAppLists({ ...filters, from, to }));
    },
    [filters],
  );
  const zoomOut = useCallback(() => {
    const stack = zoomHistoryRef.current;
    if (stack.length === 0) return;
    const target = stack[stack.length - 1];
    setZoomHistory(stack.slice(0, -1));
    setFilters((cur) => {
      const next: LogFilterParams = { ...cur };
      if (target.from !== undefined) next.from = target.from;
      else delete next.from;
      if (target.to !== undefined) next.to = target.to;
      else delete next.to;
      return next;
    });
  }, []);
  useEffect(() => {
    const onPopState = () => {
      const parsed = withHostAppLists(parseFiltersFromUrl());
      const curFrom = filtersRef.current.from;
      const curTo = filtersRef.current.to;
      setFilters(parsed);
      setViewMode(parseViewModeFromUrl());
      setPatternSort(parsePatternSortFromUrl());
      if (!parsed.pattern_id) {
        setActivePattern(null);
        setMissingPatternId(null);
      }
      setZoomHistory((prev) => {
        if (parsed.from === curFrom && parsed.to === curTo) return prev;
        for (let i = prev.length - 1; i >= 0; i -= 1) {
          if (prev[i].from === parsed.from && prev[i].to === parsed.to) {
            return prev.slice(0, i);
          }
        }
        return [];
      });
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const sourcesKey = activeSources.join(',');
  const appsKey = activeApps.join(',');
  const notSourcesKey = (filters.exclude_sources ?? []).join(',');
  const notAppsKey = (filters.exclude_apps ?? []).join(',');

  const streamRetryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const streamRetryAttemptRef = useRef<number>(0);
  const [streamPausedForHidden, setStreamPausedForHidden] = useState<boolean>(false);
  const streamPausedForHiddenRef = useRef<boolean>(false);
  streamPausedForHiddenRef.current = streamPausedForHidden;
  const hiddenPauseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const filtersToRef = useRef<string | undefined>(filters.to);
  filtersToRef.current = filters.to;
  const { catchUpLiveLogs, startCatchUpPeriod, fillStreamGap, noteStreamBroken } = buffer;
  const catchUpLiveLogsRef = useRef(catchUpLiveLogs);
  catchUpLiveLogsRef.current = catchUpLiveLogs;
  const fillStreamGapRef = useRef(fillStreamGap);
  fillStreamGapRef.current = fillStreamGap;

  // Connect to SSE stream
  const eventSourceRef = useRef<EventSource | null>(null);

  // Close SSE immediately when leaving/refreshing the page, and pause it after the tab has
  // stayed hidden for SSE_HIDDEN_PAUSE_MS so background tabs do not stall reverse-proxy HTTP/2 connections.
  useEffect(() => {
    const clearHiddenTimer = () => {
      if (hiddenPauseTimerRef.current !== null) {
        clearTimeout(hiddenPauseTimerRef.current);
        hiddenPauseTimerRef.current = null;
      }
    };
    const scheduleHiddenPause = () => {
      clearHiddenTimer();
      hiddenPauseTimerRef.current = setTimeout(() => {
        hiddenPauseTimerRef.current = null;
        if (document.visibilityState === 'hidden') {
          // Set the ref now, not at the next render: on iOS the overdue timer of a locked page can run
          // just before the page turns visible, and the visibility handler must see the pause to resume
          streamPausedForHiddenRef.current = true;
          startCatchUpPeriod();
          setStreamPausedForHidden(true);
        }
      }, SSE_HIDDEN_PAUSE_MS);
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        scheduleHiddenPause();
      } else {
        clearHiddenTimer();
        if (streamPausedForHiddenRef.current) {
          // Add the logs missed while hidden first, then reconnect, so live rows stay in time order
          const resume = () => setStreamPausedForHidden(false);
          if (filtersToRef.current) resume();
          else {
            void catchUpLiveLogs().then((stillCurrent) => {
              if (stillCurrent && document.visibilityState !== 'hidden') resume();
            });
          }
        }
      }
    };
    const onPageHide = () => {
      clearHiddenTimer();
      startCatchUpPeriod();
      if (streamRetryTimerRef.current !== null) {
        clearTimeout(streamRetryTimerRef.current);
        streamRetryTimerRef.current = null;
      }
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
    };
    // Reconnect SSE if the browser restores this page from bfcache after pagehide closed it
    const onPageShow = (e: PageTransitionEvent) => {
      if (!e.persisted || filtersToRef.current || eventSourceRef.current) return;
      clearHiddenTimer();
      void catchUpLiveLogs().then((stillCurrent) => {
        if (!stillCurrent) return;
        if (document.visibilityState === 'hidden') {
          streamPausedForHiddenRef.current = true;
          setStreamPausedForHidden(true);
          return;
        }
        setStreamPausedForHidden(false);
        setStreamReconnectNonce((n) => n + 1);
      });
    };
    if (document.visibilityState === 'hidden') {
      scheduleHiddenPause();
    }
    document.addEventListener('visibilitychange', onVisibilityChange);
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      clearHiddenTimer();
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('pageshow', onPageShow);
    };
  }, [catchUpLiveLogs, startCatchUpPeriod]);

  useEffect(() => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }

    setStreamDisconnected(false);
    resetSkipped();

    // If viewing a bounded historical range (to is specified) or paused while hidden, skip live SSE
    if (filters.to || streamPausedForHidden) {
      return;
    }

    const params = new URLSearchParams();
    if (filters.severity_max !== undefined) params.set('severity_max', filters.severity_max.toString());
    if (sourcesKey) params.set('source', sourcesKey);
    if (appsKey) params.set('app_name', appsKey);
    if (notSourcesKey) params.set('exclude_source', notSourcesKey);
    if (notAppsKey) params.set('exclude_app', notAppsKey);
    if (filters.pattern_id !== undefined && filters.pattern_id !== null) {
      params.set('pattern_id', String(filters.pattern_id));
    }

    const streamUrl = `/api/logs/stream${params.toString() ? `?${params.toString()}` : ''}`;
    const es = new EventSource(streamUrl);
    eventSourceRef.current = es;
    let lastEventAt = Date.now();
    const noteEvent = () => {
      lastEventAt = Date.now();
    };

    es.addEventListener('ping', noteEvent);

    es.addEventListener('log', (event: MessageEvent) => {
      noteEvent();
      try {
        const entry: LogEntry = JSON.parse(event.data);

        // Live logs are matched against the search query here; the stream filters only the rest
        const compiledQuery = compiledQueryRef.current;
        if (compiledQuery.lowered && !matchesSearchQuery(entry, compiledQuery)) {
          return;
        }

        queueLiveLog(entry);
      } catch (e) {
        console.error('Error parsing SSE log event', e);
      }
    });

    // The server dropped entries this stream could not keep up with: the rows shown are not every new log
    es.addEventListener('skipped', (event: MessageEvent) => {
      noteEvent();
      try {
        noteSkipped(Number(JSON.parse(event.data).count));
      } catch (e) {
        console.error('Error parsing SSE skipped event', e);
      }
    });

    // An open stream that has gone silent: add the logs it missed, then connect again
    const silenceTimer = setInterval(() => {
      if (document.visibilityState !== 'visible' || es.readyState !== 1) return;
      if (Date.now() - lastEventAt < STREAM_SILENCE_RECONNECT_MS) return;
      clearInterval(silenceTimer);
      console.warn('Live stream silent, reconnecting');
      es.close();
      if (eventSourceRef.current === es) eventSourceRef.current = null;
      void catchUpLiveLogsRef.current().then((stillCurrent) => {
        if (!stillCurrent) return;
        if (document.visibilityState === 'hidden') {
          streamPausedForHiddenRef.current = true;
          setStreamPausedForHidden(true);
          return;
        }
        setStreamReconnectNonce((n) => n + 1);
      });
    }, STREAM_SILENCE_CHECK_MS);

    es.onopen = () => {
      noteEvent();
      streamRetryAttemptRef.current = 0;
      setStreamDisconnected(false);
      void fillStreamGapRef.current();
    };

    es.onerror = (e) => {
      console.warn('SSE stream error', e);
      noteStreamBroken();
      // EventSource.CLOSED (2): the browser will not reconnect on its own (non-200 response, 401, proxy restart)
      if (es.readyState !== 2) return;
      setStreamDisconnected(true);
      if (streamRetryTimerRef.current !== null) return;
      const attempt = streamRetryAttemptRef.current++;
      const delayMs = Math.min(2000 * 2 ** attempt, 30000);
      streamRetryTimerRef.current = setTimeout(async () => {
        streamRetryTimerRef.current = null;
        try {
          const status = await getAuthStatus();
          if (!status.authenticated) {
            window.dispatchEvent(new CustomEvent('logshed:unauthorized', { detail: { message: 'Session expired' } }));
            return;
          }
        } catch {
          // apiFetch dispatches logshed:unauthorized on a 401; other errors fall through to a retry
        }
        setStreamReconnectNonce((n) => n + 1);
      }, delayMs);
    };

    return () => {
      clearInterval(silenceTimer);
      if (streamRetryTimerRef.current !== null) {
        clearTimeout(streamRetryTimerRef.current);
        streamRetryTimerRef.current = null;
      }
      es.close();
      eventSourceRef.current = null;
      dropQueuedLiveLogs();
    };
  }, [filters.severity_max, filters.to, filters.pattern_id, sourcesKey, appsKey, notSourcesKey, notAppsKey, queueLiveLog, dropQueuedLiveLogs, streamReconnectNonce, streamPausedForHidden, noteSkipped, resetSkipped, noteStreamBroken]);

  // Keep activePattern metadata in sync when pattern_id comes from the URL or changes
  useEffect(() => {
    const pid = filters.pattern_id;
    if (!pid) {
      setActivePattern(null);
      return;
    }
    if (activePattern && activePattern.id === pid) return;
    const controller = new AbortController();
    fetchPatternDetail(pid, { signal: controller.signal })
      .then((detail) => {
        if (!controller.signal.aborted) setActivePattern(detail);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setActivePattern(null);
        if (err instanceof ApiError && err.status === 404) setMissingPatternId(pid);
      });
    return () => controller.abort();
  }, [filters.pattern_id, activePattern]);

  const handleSelectPattern = useCallback(
    (pat: PatternSummary) => {
      // Push the current Patterns URL into browser history before switching to Logs so Back
      // returns to the Patterns view instead of leaving the Console.
      try {
        window.history.pushState(null, '', window.location.pathname + window.location.search);
      } catch {
        // Ignore URL manipulation failures in restricted environments
      }
      setActivePattern({
        id: pat.id,
        app_name: pat.app_name,
        template: pat.template,
        sample_message: pat.sample_message,
        is_overflow: pat.is_overflow,
        first_seen: pat.first_seen,
        last_seen: pat.last_seen,
        min_severity: pat.min_severity,
        total_count: pat.total_count,
      });
      // The search stays: it was read against templates, and in Logs it reads the pattern's lines
      setFilters((prev) => ({ ...prev, pattern_id: pat.id }));
      setViewMode('logs');
    },
    [],
  );

  const handleClearPatternFilter = useCallback(() => {
    setActivePattern(null);
    setFilters((prev) => {
      const next = { ...prev };
      delete next.pattern_id;
      return next;
    });
  }, []);

  const handleChangeViewMode = useCallback((next: 'logs' | 'patterns') => {
    if (next === 'patterns') {
      setActivePattern(null);
      setFilters((prev) => {
        if (prev.pattern_id === undefined) return prev;
        const cleaned = { ...prev };
        delete cleaned.pattern_id;
        return cleaned;
      });
    }
    setViewMode(next);
  }, []);

  const reconnectStream = () => {
    if (streamRetryTimerRef.current !== null) {
      clearTimeout(streamRetryTimerRef.current);
      streamRetryTimerRef.current = null;
    }
    streamRetryAttemptRef.current = 0;
    setStreamReconnectNonce((n) => n + 1);
  };

  // A finger lifting: scrolling may still glide on. At the top, auto-scroll resumes, as a scroll to the top
  // does while no finger is down (a slow drag to the top sends no scroll event after the lift).
  const liftFinger = () => {
    isTouchingRef.current = false;
    buffer.noteScrollActivity();
    if (!autoScroll && parentRef.current && parentRef.current.scrollTop <= 5) {
      setAutoScroll(true);
      setMissedLogsCount(0);
    }
  };

  // When the cursor last scrolled the list: reaching the top that way (Home) keeps auto-scroll paused.
  // Never at first, not 0: the page's clock starts at 0, so 0 would count as just now.
  const cursorScrollAtRef = useRef<number>(-Infinity);

  // Scroll detection to pause auto-scroll when scrolling down, and load more when near bottom
  const handleScroll = () => {
    if (!parentRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = parentRef.current;
    const isAtTop = scrollTop <= 5;

    // Our own scroll anchoring is not the user scrolling
    const anchored = buffer.anchoredScrollTopRef.current;
    buffer.anchoredScrollTopRef.current = null;
    if (anchored === null || Math.abs(scrollTop - anchored) > 1) buffer.noteScrollActivity();

    if (isAtTop) {
      endResumingToTop();
      const scrolledByCursor = performance.now() - cursorScrollAtRef.current < 500;
      if (!autoScroll && !isTouchingRef.current && !scrolledByCursor) {
        setAutoScroll(true);
        setMissedLogsCount(0);
      }
    } else if (!buffer.resumingToTopRef.current) {
      if (autoScroll) {
        isAutoScrollRef.current = false;
        setAutoScroll(false);
      }
    }

    // If operator scrolled near bottom (< 300px from bottom), load older logs
    if (scrollHeight - scrollTop - clientHeight < 300) {
      if (hasMoreLogs && !isLoadingMoreRef.current && !isLoadingHistory) {
        loadMoreLogs();
      }
    }
  };

  // Virtualizer with fixed row heights (mobile cards or desktop rows)
  const rowVirtualizer = useVirtualizer({
    count: logs.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => (isMobile ? MOBILE_LOG_ROW_HEIGHT : DESKTOP_LOG_ROW_HEIGHT),
    overscan: isMobile ? 12 : 25,
    // Key rows by log id: prepending a batch then leaves existing rows (and LogRow memo) untouched
    getItemKey: (index) => logs[index]?.id ?? index,
  });

  // Cached row sizes come from the previous layout's estimate; re-measure when
  // crossing the mobile breakpoint so cards don't overlap at 28px offsets.
  useEffect(() => {
    rowVirtualizer.measure();
  }, [isMobile, rowVirtualizer]);

  // Keyboard row cursor. The list keeps DOM focus (rows mount and unmount as it scrolls) and
  // names the cursor row with aria-activedescendant. Tracked by log id, so it stays on its log
  // when live rows are added above it; -1 when unset or the log has left the buffer.
  const [cursorLogId, setCursorLogId] = useState<number | null>(null);
  // The cursor is outlined only while the keyboard is in use: a key on the list shows it, a mouse
  // press on the list hides it. A mouse user who opens or ticks rows never sees it.
  const [cursorOutlined, setCursorOutlined] = useState<boolean>(false);
  // Set by a mouse press on the list and cleared by any key but a lone modifier, or by leaving the
  // list: while set, the list draws no focus ring. Chromium counts a lone Shift (held for a Shift-click
  // range after ticking a row) as keyboard use, and would otherwise ring the whole list.
  const [listMousePressed, setListMousePressed] = useState<boolean>(false);
  const cursorIndex = useMemo(
    () => (cursorLogId === null ? -1 : logs.findIndex((l) => l.id === cursorLogId)),
    [cursorLogId, logs],
  );

  // The cursor follows the log open in the detail drawer (also when it moves to the newer or older
  // log there), so closing the drawer leaves the cursor on the last log viewed. A log opened from the
  // drawer's Surrounding Context that the list has not loaded leaves the cursor where it was.
  useEffect(() => {
    if (activeLogDetail && logsRef.current.some((l) => l.id === activeLogDetail.id)) setCursorLogId(activeLogDetail.id);
  }, [activeLogDetail, logsRef]);

  const handleListKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (!['Shift', 'Control', 'Alt', 'Meta'].includes(e.key)) setListMousePressed(false);
    // Only keys pressed on the list itself, not on buttons inside it (such as the empty-state ones)
    if (e.target !== e.currentTarget || e.ctrlKey || e.metaKey || e.altKey) return;
    const count = logs.length;
    if (count === 0) return;
    const rowHeight = isMobile ? MOBILE_LOG_ROW_HEIGHT : DESKTOP_LOG_ROW_HEIGHT;
    const pageRows = Math.max(1, Math.floor(e.currentTarget.clientHeight / rowHeight) - 1);
    // Without a cursor, the first key lands on the first row in view
    const scrollTop = e.currentTarget.scrollTop;
    const firstInView = rowVirtualizer.getVirtualItems().find((item) => item.start + item.size > scrollTop)?.index ?? 0;
    const current = cursorIndex >= 0 ? cursorIndex : null;
    let next: number;
    if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', 'Enter', ' '].includes(e.key)) {
      setCursorOutlined(true);
    }
    switch (e.key) {
      case 'ArrowDown':
        next = current === null ? firstInView : current + 1;
        break;
      case 'ArrowUp':
        next = current === null ? firstInView : current - 1;
        break;
      case 'PageDown':
        next = (current ?? firstInView) + pageRows;
        break;
      case 'PageUp':
        next = (current ?? firstInView) - pageRows;
        break;
      case 'Home':
        next = 0;
        break;
      case 'End':
        next = count - 1;
        break;
      case 'Enter':
        if (current === null) return;
        e.preventDefault();
        setActiveLogDetail(logs[current]);
        return;
      case ' ':
        if (current === null) return;
        e.preventDefault();
        selection.toggleSelectLog(logs[current], current, e.shiftKey);
        return;
      default:
        return;
    }
    e.preventDefault();
    const index = Math.min(count - 1, Math.max(0, next));
    // Moving the cursor pauses auto-scroll, as scrolling down does, so live rows arriving above it
    // keep the view (and the cursor row) in place instead of carrying it down the list
    endResumingToTop();
    buffer.pauseAutoScroll();
    setCursorLogId(logs[index].id);
    cursorScrollAtRef.current = performance.now();
    rowVirtualizer.scrollToIndex(index, { align: 'auto' });
  };
  // aria-activedescendant may only name a row that is in the DOM
  const cursorRowRendered =
    cursorIndex >= 0 && rowVirtualizer.getVirtualItems().some((item) => item.index === cursorIndex);

  // Scroll the focused log into view once it is loaded, paging older logs (newest first) until it is found
  useEffect(() => {
    if (focusLogId === null || focusScrolledRef.current || isLoadingHistory || logs.length === 0) return;
    const index = logs.findIndex((l) => l.id === focusLogId);
    if (index >= 0) {
      focusScrolledRef.current = true;
      // Stop the initial load from scrolling back to the top, and keep live rows from moving the list
      isAutoScrollRef.current = false;
      setAutoScroll(false);
      rowVirtualizer.scrollToIndex(index, { align: 'center' });
      return;
    }
    if (hasMoreLogs && !isLoadingMore && focusPagesLoadedRef.current < MAX_FOCUS_PAGES) {
      focusPagesLoadedRef.current += 1;
      isAutoScrollRef.current = false;
      loadMoreLogs();
    }
  }, [focusLogId, logs, isLoadingHistory, hasMoreLogs, isLoadingMore, loadMoreLogs, rowVirtualizer, isAutoScrollRef, setAutoScroll]);

  const virtualItems = rowVirtualizer.getVirtualItems();
  const lastVirtualItem = virtualItems.length > 0 ? virtualItems[virtualItems.length - 1] : null;

  const lastVirtualItemIndex = lastVirtualItem?.index;

  useEffect(() => {
    if (lastVirtualItemIndex === undefined) return;
    if (
      lastVirtualItemIndex >= logs.length - 15 &&
      hasMoreLogs &&
      !isLoadingMoreRef.current &&
      !isLoadingHistory
    ) {
      loadMoreLogs();
    }
  }, [lastVirtualItemIndex, logs.length, hasMoreLogs, isLoadingHistory, loadMoreLogs, isLoadingMoreRef]);

  const toggleQuickSource = (src: string) => {
    setFilters((prev) => withHosts(prev, toggleListValue(hostFilterList(prev), src)));
  };

  const toggleQuickApp = (app: string) => {
    setFilters((prev) => withApps(prev, toggleListValue(appFilterList(prev), app)));
  };

  const chips = useQuickFilterChips({
    logs,
    filters,
    activeHosts: activeSources,
    activeApps,
    allAvailableSources: facets.allAvailableSources,
    allAvailableApps: facets.allAvailableApps,
    availableAppsForSelectedHosts: facets.availableAppsForSelectedHosts,
    availableSourcesForSelectedApps: facets.availableSourcesForSelectedApps,
    rerankRef: chipRerankRef,
  });

  // Saved views are shared by the search bar (Views menu, mobile drawer) and the pinned chips below
  const savedViews = useSavedViews();
  const pinnedViews = useMemo(() => savedViews.views.filter((v) => v.is_pinned), [savedViews.views]);
  const activeSavedView = useMemo(() => findActiveView(savedViews.views, filters), [savedViews.views, filters]);

  const filtersActive = useMemo(() => hasActiveLogFilters(filters), [filters]);

  const { selectedLogIds } = selection;
  // The Download Logs dialog, and which logs it offers first; null while it is closed
  const [downloadScope, setDownloadScope] = useState<DownloadScope | null>(null);
  // Keep DownloadLogsDialog mounted after its first open so Format and Mask secrets stay as last chosen
  const [downloadDialogMounted, setDownloadDialogMounted] = useState<boolean>(false);
  const openDownloadDialog = useCallback((scope: DownloadScope) => {
    setDownloadDialogMounted(true);
    setDownloadScope(scope);
  }, []);
  const selectedLogs = useMemo(() => {
    if (selectedLogIds.size === 0) return EMPTY_SELECTED_LOGS;
    return logs.filter((l) => selectedLogIds.has(l.id));
  }, [logs, selectedLogIds]);
  // The ticked rows still in the list, as "Download (N)" counts them
  const selectedIdList = useMemo(() => selectedLogs.map((l) => l.id), [selectedLogs]);

  const handleLaunchAiAnalysis = () => {
    if (selectedLogs.length > 0) {
      onDiagnoseAi(selectedLogs);
    }
  };

  const handleDeleteSelected = async () => {
    // Not selectedLogIds: it keeps ticks of rows the list has dropped, which the dialog does not count
    const targetIds = new Set(selectedIdList);
    await deleteLogs({ log_ids: Array.from(targetIds) });
    buffer.removeRows(targetIds);
    selection.deselectAll();
    setShowDeleteSelectedConfirm(false);
  };

  const clearLogsBuffer = () => {
    buffer.clear();
    chipRerankRef.current = true;
    selection.deselectAll();
  };

  const { scrollToTopLive } = buffer;
  const { deselectAll } = selection;
  const handleResetFilters = useCallback(() => {
    setZoomHistory([]);
    setFilters({});
    deselectAll();
    scrollToTopLive('instant');
  }, [deselectAll, scrollToTopLive]);

  const lastResetSignalRef = useRef<number>(resetSignal ?? 0);
  useEffect(() => {
    if (resetSignal === undefined || resetSignal === lastResetSignalRef.current) return;
    lastResetSignalRef.current = resetSignal;
    setZoomHistory([]);
    setFilters({});
    setActivePattern(null);
    setMissingPatternId(null);
    setFocusLogId(null);
    setViewMode('logs');
    setPatternSort(DEFAULT_PATTERN_SORT);
    deselectAll();
    scrollToTopLive('instant');
    try {
      if (window.location.pathname !== '/' || window.location.search !== '' || window.location.hash !== '') {
        window.history.replaceState(null, '', '/');
      }
    } catch {
      // Ignore URL manipulation failures in restricted environments
    }
  }, [resetSignal, deselectAll, scrollToTopLive]);

  // The logs fetched around one in the drawer join the list (in time order). The ticked rows stay as
  // they were, as when a row's own Explain with AI icon is used: the AI dialog lists what it sends.
  const explainFromDrawer = (target: LogEntry[]) => {
    buffer.mergeRows(target);
    onDiagnoseAi(target);
  };

  // The drawer's log in the list (newest first): Newer is the row above, Older the row below
  const detailIndex = activeLogDetail ? logs.findIndex((l) => l.id === activeLogDetail.id) : -1;

  const emptyKind: ConsoleEmptyKind | null =
    isLoadingHistory && logs.length === 0
      ? 'loading'
      : logs.length > 0
      ? null
      : filtersActive
      ? 'no-match'
      : databaseHasLogs === false
      ? 'first-run'
      : 'waiting';

  // A desktop heading whose right edge drags to resize its column
  const resizableHeading = (col: ResizableColumn, heading: string, name: string) => {
    const { min, max } = columns.bounds(col);
    return (
      <div className="relative self-stretch flex items-center min-w-0 pr-3">
        <span className="overflow-x-clip text-ellipsis whitespace-nowrap text-trim">{heading}</span>
        <ColumnResizeHandle
          label={name}
          width={columns.widths[col]}
          min={min}
          max={max}
          onPreview={(px) => columns.preview(col, px)}
          onCommit={(px) => columns.commit(col, px)}
          onReset={() => columns.reset(col)}
        />
      </div>
    );
  };

  const quickFilterProps: QuickFilterChipsProps = {
    pinnedViews,
    activeSavedView,
    onApplySavedView: handleApplySavedView,
    onResetFilters: handleResetFilters,
    hostChips: chips.hostChips,
    appChips: chips.appChips,
    activeHosts: activeSources,
    activeApps,
    selectableHosts: chips.selectableHosts,
    selfReportedHosts: facets.selfReportedHosts,
    onToggleHost: toggleQuickSource,
    onToggleApp: toggleQuickApp,
  };

  const streamToolbar = (
    <StreamToolbar
      isMobile={isMobile}
      {...quickFilterProps}
      bufferSize={logs.length}
      hasSelection={selectedLogIds.size > 0}
      onSelectAll={selection.selectAll}
      onDeselectAll={selection.deselectAll}
      historicalRange={Boolean(filters.to)}
      autoScroll={autoScroll}
      onToggleAutoScroll={() => (autoScroll ? setAutoScroll(false) : buffer.resumeAutoScroll())}
      onClearBuffer={clearLogsBuffer}
      onDownload={() => openDownloadDialog('search')}
      histogramShown={histogramShown}
      onToggleHistogram={toggleHistogram}
      chartButtonRef={chartButtonRef}
      showHistogramCallout={showHistogramCallout}
      onDismissHistogramCallout={dismissHistogramCallout}
      viewMode={viewMode}
    />
  );

  return (
    <div className="flex flex-col h-full min-h-0 flex-1 bg-canvas select-text overflow-hidden">
      {/* Top Filter & Search Controls (Supports Pull-to-Refresh on Mobile) */}
      <div {...(isMobile && pullTouchHandlers ? pullTouchHandlers : {})} className="shrink-0 select-none">
        {/* Search & Filter Bar with Integrated Saved Views */}
        <LogSearchBar
          timeZone={serverTimezone || undefined}
          isMobile={isMobile}
          viewMode={viewMode}
          onChangeViewMode={handleChangeViewMode}
          filters={filters}
          onFilterChange={handleFilterChange}
          onSearch={() => buffer.loadInitialLogs()}
          onReset={handleResetFilters}
          resetSignal={resetSignal}
          availableSources={facets.availableSourcesForSelectedApps}
          availableApps={facets.availableAppsForSelectedHosts}
          onApplySavedView={handleApplySavedView}
          savedViews={savedViews}
          // The chart above the list gives the counts, so the bar leaves its own out (it costs room on phones)
          totalCount={histogramShown ? undefined : (buffer.totalCount ?? undefined)}
          totalCapped={buffer.totalCapped}
          queryFallbackReason={buffer.queryFallbackReason}
          facetsTruncated={facets.facetsTruncated}
          facetsLimit={facets.facetsLimit}
          mobileToolbar={isMobile ? streamToolbar : undefined}
        />

        {/* Stream Controls & Filter Pills Bar (on phones it is part of the search bar) */}
        {!isMobile && (
          <div className="bg-surface px-3 py-1.5 border-b border-line flex flex-nowrap items-center justify-between gap-2 text-xs select-none relative overflow-hidden">
            {streamToolbar}
          </div>
        )}

        {viewMode === 'logs' && isMobile && showHistogramCallout && !histogramShown && (
          <HistogramBanner onShowChart={toggleHistogram} onDismiss={dismissHistogramCallout} />
        )}

        {viewMode === 'logs' && histogramShown && patternChartBlocked && (
          <p
            data-testid="histogram-pattern-note"
            className="shrink-0 bg-surface border-b border-line px-3 py-1 text-[11px] text-fg-muted"
          >
            The volume chart cannot combine a text search with a pattern filter.{' '}
            <Button variant="link" size="sm" onClick={() => setFilters((prev) => ({ ...prev, query: '' }))}>
              Clear search
            </Button>
          </p>
        )}

        {viewMode === 'logs' && histogramShown && !patternChartBlocked && (
          <React.Suspense
            fallback={
              <div
                aria-busy="true"
                className="relative z-10 shrink-0 bg-surface border-b border-line px-3 pt-1 pb-0.5 select-none"
                data-testid="volume-histogram-placeholder"
              >
                <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[11px] font-mono text-fg-muted">
                  <span>&nbsp;</span>
                </div>
                <div className={`relative ${isMobile ? 'h-14' : 'h-20'}`} />
              </div>
            }
          >
            <VolumeHistogram
              filters={filters}
              timeZone={serverTimezone || undefined}
              isMobile={isMobile}
              onZoom={zoomToRange}
              canZoomOut={zoomHistory.length > 0}
              onZoomOut={zoomOut}
            />
          </React.Suspense>
        )}
      </div>

      {viewMode === 'logs' && filters.pattern_id && (
        <div
          data-testid="active-pattern-banner"
          className="flex items-center gap-2 px-3 py-1.5 bg-accent-950/50 border-b border-accent-800/60 text-xs shrink-0"
        >
          <Layers className="w-3.5 h-3.5 text-accent-400 shrink-0" aria-hidden="true" />
          <span className="text-fg-muted shrink-0">Pattern:</span>
          {activePattern?.app_name && (
            <span className="font-mono text-accent-300 shrink-0">{activePattern.app_name}</span>
          )}
          {!activePattern && missingPatternId === filters.pattern_id && (
            <span data-testid="pattern-missing-note" className="text-warning-300 truncate">
              This pattern no longer exists: it went with its logs at the cleanup, or was mined again after a rename.
            </span>
          )}
          {(activePattern || missingPatternId !== filters.pattern_id) && (
            <span
              className="font-mono text-fg truncate"
              title={activePattern ? activePattern.template : `Pattern #${filters.pattern_id}`}
            >
              {activePattern
                ? activePattern.is_overflow
                  ? 'Other (ungrouped)'
                  : activePattern.template
                : `#${filters.pattern_id}`}
            </span>
          )}
          {patternScanned !== null && hasMoreLogs && (
            <span data-testid="pattern-scan-note" className="ml-auto shrink-0 flex items-center gap-2 text-fg-muted">
              <span className="hidden sm:inline">Read {logs.length > 0 ? 'up to ' : ''}{patternScanned.toLocaleString()} logs at a time</span>
              <Button variant="ghost" size="sm" onClick={() => loadMoreLogs()} disabled={isLoadingMore}>
                Look further
              </Button>
            </span>
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={handleClearPatternFilter}
            aria-label="Clear pattern filter"
            className={`${patternScanned !== null && hasMoreLogs ? '' : 'ml-auto '}shrink-0`}
          >
            <X className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Clear</span>
          </Button>
        </div>
      )}

      {viewMode === 'patterns' ? (
        <React.Suspense
          fallback={
            <div className="flex-1 flex items-center justify-center gap-2 text-xs text-fg-muted bg-canvas">
              <RefreshCw className="w-4 h-4 animate-spin text-accent-400" aria-hidden="true" />
              <span>Loading patterns...</span>
            </div>
          }
        >
          <PatternsView
            filters={filters}
            timeZone={serverTimezone || undefined}
            sortChoice={patternSort}
            onSortChange={setPatternSort}
            showRewriteMarkers={showSeverityRewriteMarkers}
            onSelectPattern={handleSelectPattern}
            onCreateDropRule={setDropRuleTargetPattern}
            onEditDropRule={setDropRuleToEdit}
            dropRulesVersion={dropRulesVersion}
          />
        </React.Suspense>
      ) : (
      /* Virtualized Table View; its style holds the resizable column widths the header and rows share */
      <div ref={tableRef} style={columns.styleVars} className="flex-1 relative overflow-hidden flex flex-col">
        {/* Table Header (Desktop only) */}
        {!isMobile && (
          <div
            ref={columns.headerRef}
            data-testid="log-table-header"
            className={`grid bg-canvas border-b border-line border-l-2 border-l-transparent text-fg-muted text-[11px] font-mono font-semibold ${logGridCols(aiEnabled)} pl-0 pr-3 py-1.5 select-none items-center`}
          >
            <div className="flex items-center justify-center">
              <Tooltip content={selectedLogIds.size > 0 ? 'Deselect all rows' : (logs.length > SELECT_ALL_LIMIT ? `Select all rows (capped at ${SELECT_ALL_LIMIT})` : 'Select all rows')}>
                {/* eslint-disable-next-line no-restricted-syntax -- bespoke table-header select-all toggle */}
                <button
                  type="button"
                  onClick={selectedLogIds.size > 0 ? selection.deselectAll : selection.selectAll}
                  disabled={logs.length === 0}
                  aria-label={selectedLogIds.size > 0 ? 'Toggle deselect all in table' : 'Toggle select all in table'}
                  className="p-1 hover:text-fg transition disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
                >
                  {selectedLogIds.size > 0 ? (
                    <CheckSquare className="w-3.5 h-3.5 text-accent-400" />
                  ) : (
                    <Square className="w-3.5 h-3.5 opacity-50 hover:opacity-100" />
                  )}
                </button>
              </Tooltip>
            </div>
            {resizableHeading('time', 'TIMESTAMP', 'Timestamp')}
            {resizableHeading('sev', 'SEV', 'Severity')}
            {resizableHeading('host', 'HOST / IP', 'Host')}
            {resizableHeading('app', 'APP / CONTAINER', 'App')}
            <div className="flex min-w-0 items-center">
              <span className="text-trim">MESSAGE</span>
            </div>
            {aiEnabled && (
              <div className="flex items-center justify-end pr-2">
                <span className="text-trim">ACTIONS</span>
              </div>
            )}
          </div>
        )}

        {buffer.loadError && (
          <div role="alert" className="shrink-0 px-3 py-1.5 bg-danger-950/60 border-b border-danger-800 text-xs text-danger-300 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-danger-400 shrink-0" />
            <span>{buffer.loadError}</span>
          </div>
        )}

        {!streamDisconnected && !filters.to && (
          <StreamLoadNote skipped={skippedCount} nearLimit={nearLimit} searching={Boolean(filters.query)} />
        )}

        {streamDisconnected && !filters.to && (
          <div role="status" className="shrink-0 px-3 py-1.5 bg-warning-950/60 border-b border-warning-800 text-xs text-warning-300 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-warning-400 shrink-0" />
            <span>Live stream disconnected</span>
            <Button
              variant="link"
              linkTone="inherit"
              onClick={reconnectStream}
            >
              Reconnect
            </Button>
          </div>
        )}

        {/* Scrollable Virtualized Area */}
        <div
          ref={parentRef}
          onScroll={handleScroll}
          onTouchStart={() => {
            isTouchingRef.current = true;
            endResumingToTop();
          }}
          onTouchEnd={liftFinger}
          onTouchCancel={liftFinger}
          onWheel={endResumingToTop}
          onMouseDown={() => {
            endResumingToTop();
            setCursorOutlined(false);
            setListMousePressed(true);
          }}
          onBlur={(e) => {
            if (e.target === e.currentTarget) setListMousePressed(false);
          }}
          // One Tab stop: the arrow, page, Home and End keys move the row cursor (handleListKeyDown)
          id="console-log-list"
          tabIndex={0}
          onKeyDown={handleListKeyDown}
          role={logs.length > 0 ? 'listbox' : 'region'}
          aria-label="Log list"
          aria-multiselectable={logs.length > 0 ? true : undefined}
          aria-activedescendant={cursorRowRendered ? logRowId(logs[cursorIndex].id) : undefined}
          className={`group/loglist flex-1 overflow-y-auto overflow-x-hidden font-mono text-xs bg-canvas relative overscroll-contain focus:outline-hidden${
            listMousePressed ? '' : ' focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent-500'
          }`}
        >
          {emptyKind !== null ? (
            <ConsoleEmptyState
              kind={emptyKind}
              onResetFilters={handleResetFilters}
              syslogPort={syslogPort}
              syslogTlsPort={syslogTlsPort}
              onOpenSourcesSettings={onOpenSourcesSettings}
            />
          ) : (
            <div
              style={{
                height: `${rowVirtualizer.getTotalSize()}px`,
                width: '100%',
                position: 'relative',
              }}
            >
              {virtualItems.map((virtualRow) => {
                const log = logs[virtualRow.index];
                if (!log) return null;

                return (
                  <LogRow
                    key={virtualRow.key}
                    log={log}
                    index={virtualRow.index}
                    isSelected={selectedLogIds.has(log.id)}
                    isMobile={isMobile}
                    aiEnabled={aiEnabled}
                    showSeverityRewriteMarkers={showSeverityRewriteMarkers}
                    isFocused={log.id === focusLogId}
                    isCursor={cursorOutlined && virtualRow.index === cursorIndex}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      height: `${virtualRow.size}px`,
                      transform: `translateY(${virtualRow.start}px)`,
                    }}
                    onSelect={selection.toggleSelectLog}
                    onClick={setActiveLogDetail}
                    onDiagnoseAi={onDiagnoseAi}
                  />
                );
              })}
            </div>
          )}

          {/* Infinite Scroll Footer: Loading Spinner or End of Range */}
          {logs.length > 0 && isLoadingMore && (
            <div className="py-2.5 flex items-center justify-center gap-2 text-fg-muted font-mono text-xs bg-canvas/90 border-t border-surface">
              <RefreshCw className="w-3.5 h-3.5 animate-spin text-accent-400" />
              <span>Loading older logs...</span>
            </div>
          )}

          {logs.length > 0 && !hasMoreLogs && !isLoadingHistory && (
            <div className="py-2.5 flex items-center justify-center text-fg-muted font-mono text-[11px] bg-canvas border-t border-surface select-none">
             - Reached the end of loaded history ({buffer.totalCapped ? '1,000+ logs' : `${logs.length.toLocaleString()} log${logs.length === 1 ? '' : 's'}`} loaded) -
            </div>
          )}

          {logs.length >= SCROLLBACK_BUFFER_SIZE && hasMoreLogs && !isLoadingMore && (
            <div className="py-2.5 flex items-center justify-center text-fg-muted font-mono text-[11px] bg-canvas border-t border-surface select-none text-center px-3">
              Screen buffer limit reached ({SCROLLBACK_BUFFER_SIZE.toLocaleString()} lines). Narrow the filters or time range to see older logs.
            </div>
          )}
        </div>

        {/* Floating Busy Indicator: filter/search reload in flight while previous results remain visible */}
        {isLoadingHistory && logs.length > 0 && (
          <div
            role="status"
            aria-live="polite"
            className="absolute top-10 left-1/2 -translate-x-1/2 z-20 pointer-events-none bg-surface/95 border border-line text-fg-soft text-xs font-mono px-3 py-1.5 rounded-full flex items-center gap-2 shadow-lg"
          >
            <RefreshCw className="w-3.5 h-3.5 animate-spin text-accent-400" />
            <span>Updating results...</span>
          </div>
        )}

        {/* Floating Pause/Resume Banner */}
        {!autoScroll && missedLogsCount > 0 && (
          <div className="absolute bottom-4 left-1/2 -translate-x-1/2 z-20 shadow-xl w-[92%] sm:w-auto max-w-md flex justify-center">
            {/* eslint-disable-next-line no-restricted-syntax -- bespoke floating two-line resume-stream pill */}
            <button
              type="button"
              onClick={buffer.resumeAutoScroll}
              className="w-full sm:w-auto bg-accent-700 hover:bg-accent-600 text-on-fill text-xs font-semibold px-4 py-2 rounded-xl sm:rounded-full flex items-center justify-center gap-2 shadow-lg transition"
            >
              <ArrowUp className="w-3.5 h-3.5 animate-bounce shrink-0" />
              <div className="flex flex-col items-center justify-center text-center leading-tight">
                <span>Auto-scroll paused ({missedLogsCount} new log{missedLogsCount === 1 ? '' : 's'} at top)</span>
                <span className="text-accent-200 text-[11px] font-normal">Click to jump to top</span>
              </div>
            </button>
          </div>
        )}
      </div>
      )}

      {/* Floating Multi-Select Action Bar */}
      {viewMode === 'logs' && selectedLogs.length > 0 && (
        <SelectionActionBar
          selectedLogs={selectedLogs}
          aiEnabled={aiEnabled}
          onDeselectAll={selection.deselectAll}
          onDelete={() => setShowDeleteSelectedConfirm(true)}
          onAnalyze={handleLaunchAiAnalysis}
          onDownload={() => openDownloadDialog('selected')}
        />
      )}

      {/* Log Detail Slide-Over Inspector */}
      {activeLogDetail && (
        <React.Suspense fallback={null}>
          <LogDetailModal
            log={activeLogDetail}
            isOpen={Boolean(activeLogDetail)}
            onClose={() => setActiveLogDetail(null)}
            timeZone={serverTimezone}
            aiEnabled={aiEnabled}
          // The AI dialog opens on top of the drawer, so closing it shows the same log again
          onExplainWithAi={(log, ctxLogs) => explainFromDrawer(ctxLogs && ctxLogs.length > 0 ? ctxLogs : [log])}
          onInspectWithContext={explainFromDrawer}
          // Every action opens its dialog on top of the drawer, which stays on the same log
          onAddAlias={async (ip) => {
            const alias = sources.aliases[ip];
            if (!alias) {
              openDrawerDialog({ kind: 'alias', initial: { ips: [ip] } });
              return;
            }
            // The Console knows names only: the alias's other addresses, certificate names and notes are read first, so saving keeps them
            await afterDrawerRead(
              () => fetchAliases().then((list) => hostOfAddress(list, ip) ?? null, () => undefined),
              (stored) =>
                stored
                  ? openDrawerDialog({
                      kind: 'alias',
                      initial: {
                        id: stored.id, alias: stored.alias, notes: stored.notes, ips: stored.addresses.map((a) => a.ip),
                        certificateNames: stored.certificate_names,
                      },
                    })
                  : openDrawerDialog({
                      kind: 'alias',
                      initial: { ips: [ip], alias },
                      initialError:
                        stored === undefined
                          ? 'This alias could not be read: saving adds this address to the host alias with the name below.'
                          : undefined,
                    }),
            );
          }}
          onEditDockerHost={(endpointId) => {
            const host = sources.dockerEndpoints.find((h) => h.id === endpointId);
            if (host) openDrawerDialog({ kind: 'docker', host });
          }}
          onManageDeletedDockerHost={(host) => openDrawerDialog({ kind: 'deleted-docker', host })}
          dockerEndpoints={sources.dockerEndpoints}
          formerDockerAliases={sources.formerDockerAliases}
          isHostAliased={Boolean(
            sources.aliases[activeLogDetail.source_ip] ||
            (activeLogDetail.source_alias &&
              activeLogDetail.source_alias !== activeLogDetail.source_ip &&
              !activeLogDetail.host_self_reported)
          )}
          hostAliases={sources.aliases}
          onMakeAlias={async (ip, name) => {
            await saveAlias({ alias: name, ips: [ip] });
            bumpAliasVersion();
          }}
          onCreateDropRule={setDropRuleTargetLog}
          onCreateAlertRule={async (targetLog) => {
            // The dialog lists the notification channels, so they are read first; without them the rule can still be saved
            await afterDrawerRead(
              () => fetchNotificationChannels().catch(() => [] as NotificationChannel[]),
              (channels) =>
                openDrawerDialog({ kind: 'alert', prefill: alertRulePrefillFromLog(targetLog, facets.allAvailableApps), channels }),
            );
          }}
          onSeverityRule={async (targetLog, ruleId) => {
            const prefill = severityRulePrefillFromLog(targetLog);
            if (ruleId == null) {
              openDrawerDialog({ kind: 'severity', prefill, rule: null });
              return;
            }
            // The rule as stored now; one deleted since opens a new rule from the log instead
            await afterDrawerRead(
              () => fetchSeverityRules().catch(() => [] as SeverityRule[]),
              (rules) => openDrawerDialog({ kind: 'severity', prefill, rule: rules.find((r) => r.id === ruleId) ?? null }),
            );
          }}
          onDeleteLog={(deletedLog) => {
            buffer.removeRows(new Set([deletedLog.id]));
            selection.forget([deletedLog.id]);
          }}
          onNavigateNewer={() => {
            if (detailIndex > 0) setActiveLogDetail(logs[detailIndex - 1]);
          }}
          onNavigateOlder={() => {
            if (detailIndex >= 0 && detailIndex < logs.length - 1) setActiveLogDetail(logs[detailIndex + 1]);
          }}
          hasNewerLog={detailIndex > 0}
          hasOlderLog={detailIndex >= 0 && detailIndex < logs.length - 1}
          // A Surrounding Context row opens its log here, named as the Console names it (the list's row, or
          // the context row with the current aliases); one not in the loaded list steps through that context
          onInspectLog={(target) =>
            setActiveLogDetail(
              logs.find((l) => l.id === target.id) ??
                prepareLogEntry(target, sources.aliases, serverTimezone || undefined, sources.dockerAliasesRef.current)
            )
          }
          logInList={detailIndex >= 0}
        />
        </React.Suspense>
      )}

      {drawerDialog?.kind === 'alias' && (
        <HostAliasFormModal
          key={drawerDialog.key}
          initial={drawerDialog.initial}
          initialError={drawerDialog.initialError}
          onClose={() => setDrawerDialog(null)}
          onSaved={bumpAliasVersion}
        />
      )}
      {drawerDialog?.kind === 'deleted-docker' && (
        <DeletedDockerHostNotice
          host={drawerDialog.host}
          onClose={() => setDrawerDialog(null)}
          onReAdd={(initialAddHost) => openDrawerDialog({ kind: 'docker', host: null, initialAddHost })}
          onAddSyslogAlias={(ip) => openDrawerDialog({ kind: 'alias', initial: { ips: [ip] } })}
        />
      )}
      {(drawerDialog?.kind === 'docker' || drawerDialog?.kind === 'alert') && (
        <React.Suspense fallback={null}>
          {drawerDialog.kind === 'docker' ? (
            <DockerHostFormModal
              key={drawerDialog.key}
              editingHost={drawerDialog.host}
              initialAddHost={drawerDialog.initialAddHost}
              onClose={() => setDrawerDialog(null)}
              onSaved={async () => {
                // The Docker host dialog leaves closing to whoever opened it
                setDrawerDialog(null);
                bumpAliasVersion();
              }}
            />
          ) : (
            <AlertRuleModal
              key={drawerDialog.key}
              isOpen
              ruleToEdit={null}
              channels={drawerDialog.channels}
              // Every host and app, as on the Rules page, not the lists the Console's filters narrow
              availableApps={facets.allAvailableApps}
              availableHosts={facets.allAvailableSources}
              selfReportedHosts={facets.selfReportedHosts}
              isAiConfigured={aiConfigured}
              prefill={drawerDialog.prefill}
              onClose={() => setDrawerDialog(null)}
              onSuccess={() => setDrawerDialog(null)}
            />
          )}
        </React.Suspense>
      )}

      {drawerDialog?.kind === 'severity' && (
        <React.Suspense fallback={null}>
          <SeverityRuleModal
            key={drawerDialog.key}
            isOpen
            ruleToEdit={drawerDialog.rule}
            prefill={drawerDialog.rule ? null : drawerDialog.prefill}
            // Every host and app, as on the Rules page, not the lists the Console's filters narrow
            availableSources={facets.allAvailableSources}
            availableApps={facets.allAvailableApps}
            onClose={() => setDrawerDialog(null)}
            onSuccess={() => setDrawerDialog(null)}
          />
        </React.Suspense>
      )}

      {/* Drop Rule Modal: a new rule from a log row or a pattern, or the rule a pattern already has */}
      {(dropRuleTargetLog || dropRuleTargetPattern || dropRuleToEdit) && (
        <React.Suspense fallback={null}>
          <CreateDropRuleModal
            isOpen
            ruleToEdit={dropRuleToEdit}
            newerPattern={
              dropRuleToEdit
                ? dropRuleToEdit.newer_pattern
                : dropRuleTargetLog ? null : dropRuleTargetPattern?.newer_pattern
            }
            onSuccess={() => setDropRulesVersion((v) => v + 1)}
            onClose={() => {
              setDropRuleTargetLog(null);
              setDropRuleTargetPattern(null);
              setDropRuleToEdit(null);
            }}
            initialSource={
              dropRuleTargetLog
                ? dropRuleTargetLog.source_alias || dropRuleTargetLog.source_ip
                : dropRuleTargetPattern && dropRuleTargetPattern.hosts.length === 1
                  ? dropRuleTargetPattern.hosts[0]
                  : ''
            }
            initialApp={
              dropRuleTargetLog ? dropRuleTargetLog.app_name : (dropRuleTargetPattern?.app_name ?? '')
            }
            initialMessage={
              dropRuleTargetLog
                ? dropRuleMessage(dropRuleTargetLog.message)
                : (dropPatternRule?.pattern ?? '')
            }
            initialSample={
              dropRuleTargetLog
                ? stripAnsi(dropRuleTargetLog.message)
                : (dropPatternSource?.sample_message ?? '')
            }
            initialIsRegex={dropRuleTargetLog ? false : (dropPatternRule?.isRegex ?? false)}
            initialPatternTemplate={
              !dropRuleTargetLog && dropPatternSource && dropPatternRule?.isRegex ? dropPatternSource.template : null
            }
            patternCount24h={
              dropPatternSource && dropPatternCount?.id === dropPatternSource.id ? dropPatternCount.count : null
            }
            initialName={
              dropRuleTargetPattern
                ? dropRuleTargetPattern.app_name
                  ? `Drop noisy ${dropRuleTargetPattern.app_name} pattern`
                  : 'Drop noisy pattern'
                : ''
            }
            availableSources={facets.availableSourcesForSelectedApps}
            availableApps={facets.availableAppsForSelectedHosts}
          />
        </React.Suspense>
      )}

      {downloadDialogMounted && (
        <React.Suspense fallback={null}>
          <DownloadLogsDialog
            isOpen={downloadScope !== null}
            onClose={() => setDownloadScope(null)}
            filters={filters}
            selectedIds={selectedIdList}
            initialScope={downloadScope ?? 'search'}
          />
        </React.Suspense>
      )}

      {/* Delete Selected Confirmation Modal */}
      {showDeleteSelectedConfirm && (
        <DeleteSelectedDialog
          count={selectedLogs.length}
          onClose={() => setShowDeleteSelectedConfirm(false)}
          onDelete={handleDeleteSelected}
        />
      )}
    </div>
  );
};

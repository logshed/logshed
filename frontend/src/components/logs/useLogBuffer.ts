import { MutableRefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { LogEntry, LogFilterParams } from '../../types.ts';
import { fetchLogs } from '../../api/logs.ts';
import type { LogListResult } from '../../api/logs.ts';
import { getTodayKey } from '../../utils/formatters.ts';
import { useMediaQuery } from '../../utils/hooks.ts';
import {
  ProcessedLogEntry,
  mergeRowsInTimeOrder,
  prepareLogEntry,
  reapplyAliases,
  reformatTimestamps,
  restoreDockerAliases,
} from '../../utils/logEntry.ts';
import { DESKTOP_LOG_ROW_HEIGHT, MOBILE_LOG_ROW_HEIGHT } from './LogRow.tsx';

// Rows kept while auto-scroll is on, and while the user is scrolled back reading history
export const LIVE_BUFFER_SIZE = 3000;
export const SCROLLBACK_BUFFER_SIZE = 20000;
// Logs per history page
const PAGE_SIZE = 500;
// Pages of logs fetched at most when the live stream resumes, looking for the newest row already listed
const MAX_CATCH_UP_PAGES = 10;
const BATCH_FLUSH_INTERVAL_MS = 100;
// How long after the last scroll event (or a finger lifting) scrolling counts as stopped
const SCROLL_IDLE_MS = 150;
// Longest the Paused and jump-to-top buttons' smooth scroll to the top may take
const RESUME_SCROLL_MAX_MS = 1500;
/** How long live logs wait for the read of the logs stored just before the stream opened. */
export const STREAM_GAP_MAX_MS = 3000;
const SEARCH_DEBOUNCE_MS = 300;

interface LogBufferOptions {
  filters: LogFilterParams;
  serverTimezone: string;
  isMobile: boolean;
  /** The list as last rendered, kept up to date by this hook (shared with the selection) */
  logsRef: MutableRefObject<ProcessedLogEntry[]>;
  /** Latest host aliases and Docker aliases, used to prepare each row */
  aliasesRef: MutableRefObject<Record<string, string>>;
  dockerAliasesRef: MutableRefObject<Set<string>>;
  /** Moves or forgets the selection's range anchor when rows are added above it or the list is replaced */
  selectionAnchor: { shift: (rowsAdded: number) => void; clear: () => void };
  /**
   * Called with every history page and live batch before it is shown (the facets grow from them),
   * and, for the first page of a load, with that page's response and the filters it used.
   * Both must keep their identity across renders.
   */
  onLogsReceived: (logs: LogEntry[]) => void;
  onFirstPage: (page: { total: number; logs: LogEntry[] }, filters: LogFilterParams) => void;
}

/**
 * The rows of the Console list and how they arrive: the first history page for the filters (search
 * edits debounced), older pages on demand, and live logs in batches. Live rows go on top; while the
 * user is scrolled back they keep the view still, and while the user is scrolling, or the scrollback
 * buffer is full, they are held and counted until scrolling stops or auto-scroll resumes. The list
 * keeps the newest LIVE_BUFFER_SIZE rows with auto-scroll on and up to SCROLLBACK_BUFFER_SIZE while
 * scrolled back.
 */

/** Where the next pattern-filtered page starts, or null when the server found no more. */
function nextPatternCursor(res: LogListResult): { ts: string; id: number } | null {
  return res.next_before_ts != null && res.next_before_id != null ? { ts: res.next_before_ts, id: res.next_before_id } : null;
}

export function useLogBuffer({
  filters,
  serverTimezone,
  isMobile,
  logsRef,
  aliasesRef,
  dockerAliasesRef,
  selectionAnchor,
  onLogsReceived,
  onFirstPage,
}: LogBufferOptions) {
  const [logs, setLogs] = useState<ProcessedLogEntry[]>([]);
  const [autoScroll, setAutoScroll] = useState<boolean>(true);
  const [missedLogsCount, setMissedLogsCount] = useState<number>(0);
  const [isLoadingHistory, setIsLoadingHistory] = useState<boolean>(false);
  const [isLoadingMore, setIsLoadingMore] = useState<boolean>(false);
  const [hasMoreLogs, setHasMoreLogs] = useState<boolean>(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [totalCount, setTotalCount] = useState<number | null>(null);
  const [totalCapped, setTotalCapped] = useState<boolean>(false);
  const [queryFallbackReason, setQueryFallbackReason] = useState<string | null>(null);
  // Pattern filter: where the next page starts (the server reads logs newest first and keeps
  // those of the pattern), and how many logs the last page read when it stopped at its scan limit
  const patternCursorRef = useRef<{ ts: string; id: number } | null>(null);
  const [patternScanned, setPatternScanned] = useState<number | null>(null);
  const historicalOffsetRef = useRef<number>(0);
  // The newest log id seen when the screen was cleared, so a gap read leaves cleared rows out; 0 once
  // the list has loaded again
  const clearedIdRef = useRef<number>(0);
  // Set when the buffer dropped its oldest rows, until the next history page is asked for
  const trimmedRef = useRef<boolean>(false);
  const isLoadingMoreRef = useRef<boolean>(false);

  // A layout effect, so the ref holds the rows before they can be seen: Select All and Shift-click
  // read it, and a passive effect can still be pending when the first click arrives
  useLayoutEffect(() => {
    logsRef.current = logs;
  }, [logs, logsRef]);

  // Time zone and calendar day the buffer's display timestamps were last formatted with
  const formatTzRef = useRef<string>(serverTimezone);
  const formatDayRef = useRef<string>(getTodayKey(serverTimezone || undefined));
  const getFormatContext = useCallback(() => {
    const timeZone = formatTzRef.current || undefined;
    return { timeZone, todayKey: getTodayKey(timeZone) };
  }, []);

  // Rows loaded before the server time zone arrived were formatted in browser time: re-format them
  useEffect(() => {
    if (serverTimezone === formatTzRef.current) return;
    formatTzRef.current = serverTimezone;
    const fmt = getFormatContext();
    formatDayRef.current = fmt.todayKey;
    setLogs((prev) => reformatTimestamps(prev, fmt.timeZone, fmt.todayKey));
  }, [serverTimezone, getFormatContext]);

  /** Logs as list rows, with the latest aliases and the current time zone (read once per batch). */
  const prepareRows = useCallback((entries: LogEntry[]): ProcessedLogEntry[] => {
    const fmt = getFormatContext();
    return entries.map((entry) =>
      prepareLogEntry(entry, aliasesRef.current, fmt.timeZone, dockerAliasesRef.current, fmt.todayKey)
    );
  }, [getFormatContext, aliasesRef, dockerAliasesRef]);

  // Incoming SSE batch buffer & flush timer
  const incomingBufferRef = useRef<LogEntry[]>([]);
  // Live rows held back while paused and scrolling, on a touch screen or with a full scrollback buffer (newest first)
  const heldLiveRowsRef = useRef<ProcessedLogEntry[]>([]);
  const flushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Read by flushIncomingLogs, which is cached by useCallback and would otherwise keep the first layout's row height
  const isMobileRef = useRef<boolean>(isMobile);
  isMobileRef.current = isMobile;
  const parentRef = useRef<HTMLDivElement>(null);
  const isAutoScrollRef = useRef<boolean>(true);
  const pendingScrollAdjustmentRef = useRef<number>(0);
  const isTouchingRef = useRef<boolean>(false);
  // True from a scroll event (or a finger lifting) until SCROLL_IDLE_MS pass without another one, so a
  // momentum glide counts as scrolling. Mobile browsers show a scrollTop write during a drag or glide as a jump.
  const isScrollingRef = useRef<boolean>(false);
  const scrollIdleTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The scrollTop our own anchoring wrote, so its scroll event is not taken for the user's
  const anchoredScrollTopRef = useRef<number | null>(null);
  // A touch screen holds every live row while paused, until auto-scroll resumes: iOS Safari sends no
  // touch events for a finger that stops a glide, and undoes a scrollTop write made while that finger
  // rests on its next move, so a correction for rows added above shows as a jump by their height
  const isTouchScreen = useMediaQuery('(pointer: coarse)');
  const isTouchScreenRef = useRef<boolean>(isTouchScreen);
  isTouchScreenRef.current = isTouchScreen;
  // Set when held rows were dropped (more than LIVE_BUFFER_SIZE waited): they then wait for auto-scroll
  // to resume, because joining them to the list would leave a gap
  const heldRowsDroppedRef = useRef<boolean>(false);
  // Set when more logs arrived during a stream pause than a catch-up could join without a gap: the
  // list reloads once auto-scroll resumes
  const reloadOnResumeRef = useRef<boolean>(false);
  // Set by the Paused and jump-to-top buttons while the smooth scroll to the top runs, so its scroll
  // events do not pause auto-scroll again on the way up
  const resumingToTopRef = useRef<boolean>(false);
  const resumingToTopTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Keep ref updated
  useEffect(() => {
    isAutoScrollRef.current = autoScroll;
  }, [autoScroll]);

  // The buffer dropped its oldest rows: the next history page starts right after the last row kept,
  // by offset, or in a pattern view by that row (loadMoreLogs reads it from the list)
  const rewindHistory = useCallback((removed: number) => {
    historicalOffsetRef.current = Math.max(0, historicalOffsetRef.current - removed);
    trimmedRef.current = true;
    setHasMoreLogs(true);
  }, []);

  // Buffer cap, one rule for live rows and history pages: keep the newest LIVE_BUFFER_SIZE rows
  // while auto-scroll is on, and up to SCROLLBACK_BUFFER_SIZE while scrolled back. Trimming drops the
  // oldest rows, so the next history page must start that many rows earlier. Live batches trim
  // themselves in flushIncomingLogs; this catches history pages and auto-scroll turning back on.
  useLayoutEffect(() => {
    const cap = autoScroll ? LIVE_BUFFER_SIZE : SCROLLBACK_BUFFER_SIZE;
    if (logs.length <= cap) return;
    rewindHistory(logs.length - cap);
    setLogs(logs.slice(0, cap));
  }, [logs, autoScroll, rewindHistory]);

  // Rows still held (a full scrollback buffer, or a touch screen) join the top once auto-scroll resumes
  useEffect(() => {
    if (!autoScroll || heldLiveRowsRef.current.length === 0) return;
    const held = heldLiveRowsRef.current;
    heldLiveRowsRef.current = [];
    heldRowsDroppedRef.current = false;
    setLogs((prev) => {
      const existingIds = new Set(prev.map((l) => l.id));
      return [...held.filter((l) => !existingIds.has(l.id)), ...prev];
    });
    selectionAnchor.clear();
  }, [autoScroll, selectionAnchor]);

  // Maintain scroll anchoring when new logs arrive while auto-scroll is paused
  useLayoutEffect(() => {
    if (pendingScrollAdjustmentRef.current > 0) {
      const adjustment = pendingScrollAdjustmentRef.current;
      pendingScrollAdjustmentRef.current = 0;
      if (parentRef.current && !isAutoScrollRef.current) {
        parentRef.current.scrollTop += adjustment;
        anchoredScrollTopRef.current = parentRef.current.scrollTop;
      }
    }
  }, [logs]);

  // Put prepared live rows (newest first) at the top of the list
  const prependLiveRows = useCallback((prepared: ProcessedLogEntry[]) => {
    // "Today" is checked once per batch; after midnight the rows already shown get their date back
    const fmt = getFormatContext();
    const dayChanged = fmt.todayKey !== formatDayRef.current;
    formatDayRef.current = fmt.todayKey;

    // Trim to the buffer cap here rather than leaving it to the cap effect, which would render every
    // batch twice once the buffer is full: once grown, then again trimmed
    const cap = isAutoScrollRef.current ? LIVE_BUFFER_SIZE : SCROLLBACK_BUFFER_SIZE;
    const removed = logsRef.current.length + prepared.length - cap;
    if (removed > 0) rewindHistory(removed);
    setLogs((prev) => {
      const base = dayChanged ? reformatTimestamps(prev, fmt.timeZone, fmt.todayKey) : prev;
      const next = [...prepared, ...base];
      return next.length > cap ? next.slice(0, cap) : next;
    });

    selectionAnchor.shift(prepared.length);

    if (!isAutoScrollRef.current) {
      // Anchor scroll position by compensating for prepended items' height
      pendingScrollAdjustmentRef.current += prepared.length * (isMobileRef.current ? MOBILE_LOG_ROW_HEIGHT : DESKTOP_LOG_ROW_HEIGHT);
    } else if (parentRef.current && !isTouchingRef.current) {
      requestAnimationFrame(() => {
        if (parentRef.current && isAutoScrollRef.current && !isTouchingRef.current) {
          parentRef.current.scrollTop = 0;
        }
      });
    }
  }, [getFormatContext, logsRef, rewindHistory, selectionAnchor]);

  // Rows held while the user was scrolling join the list in one batch, with one scroll correction,
  // once scrolling has stopped. Rows held because the scrollback buffer is full, or on a touch screen,
  // wait for auto-scroll.
  const releaseHeldLiveRows = useCallback(() => {
    const held = heldLiveRowsRef.current;
    if (
      held.length === 0 ||
      isTouchScreenRef.current ||
      isAutoScrollRef.current ||
      isTouchingRef.current ||
      isScrollingRef.current ||
      heldRowsDroppedRef.current ||
      logsRef.current.length + held.length > SCROLLBACK_BUFFER_SIZE
    ) {
      return;
    }
    heldLiveRowsRef.current = [];
    const existingIds = new Set(logsRef.current.map((l) => l.id));
    const fresh = held.filter((l) => !existingIds.has(l.id));
    if (fresh.length > 0) prependLiveRows(fresh);
  }, [prependLiveRows, logsRef]);

  // A scroll event or a lifted finger: scrolling counts as stopped SCROLL_IDLE_MS after the last one
  const noteScrollActivity = useCallback(() => {
    isScrollingRef.current = true;
    if (scrollIdleTimerRef.current !== null) clearTimeout(scrollIdleTimerRef.current);
    scrollIdleTimerRef.current = setTimeout(() => {
      scrollIdleTimerRef.current = null;
      isScrollingRef.current = false;
      releaseHeldLiveRows();
    }, SCROLL_IDLE_MS);
  }, [releaseHeldLiveRows]);

  useEffect(() => () => {
    if (scrollIdleTimerRef.current !== null) clearTimeout(scrollIdleTimerRef.current);
    if (resumingToTopTimerRef.current !== null) clearTimeout(resumingToTopTimerRef.current);
  }, []);

  // Flush incoming buffered SSE logs to React state in a single batch
  const flushIncomingLogs = useCallback(() => {
    if (incomingBufferRef.current.length === 0) return;

    const toFlush = incomingBufferRef.current;
    incomingBufferRef.current = [];

    // Incrementally update facets with new incoming logs
    onLogsReceived(toFlush);

    // toFlush is in arrival order (oldest first, newest last): reverse it so the newest log is at the top
    const prepared = prepareRows(toFlush).reverse();

    if (!isAutoScrollRef.current) {
      setMissedLogsCount((prev) => prev + toFlush.length);
      // Scrolled back on a touch screen, still scrolling, or with a full scrollback buffer: hold new rows
      // (counted in the "N new" banner). Moving the list under a finger or a glide shows as a jump on
      // phones, and trimming the full buffer would cut the history the user is reading.
      const bufferFull = logsRef.current.length + heldLiveRowsRef.current.length + prepared.length > SCROLLBACK_BUFFER_SIZE;
      if (
        heldLiveRowsRef.current.length > 0 ||
        bufferFull ||
        isTouchScreenRef.current ||
        isTouchingRef.current ||
        isScrollingRef.current
      ) {
        const held = [...prepared, ...heldLiveRowsRef.current];
        if ((bufferFull || isTouchScreenRef.current) && held.length > LIVE_BUFFER_SIZE) {
          heldRowsDroppedRef.current = true;
          heldLiveRowsRef.current = held.slice(0, LIVE_BUFFER_SIZE);
        } else {
          heldLiveRowsRef.current = held;
        }
        return;
      }
    }

    prependLiveRows(prepared);
  }, [onLogsReceived, prepareRows, prependLiveRows, logsRef]);

  // Set when the stream breaks (a LogShed restart) and once a catch-up ends: logs stored from then
  // until the stream opens again are in neither, so fillStreamGap reads them when it has opened
  const streamGapRef = useRef<boolean>(false);
  // Logs the reopened stream delivered while fillStreamGap reads the older ones, else null
  const gapWaitingRef = useRef<LogEntry[] | null>(null);

  /** Queues a live log; queued logs join the list together, at most BATCH_FLUSH_INTERVAL_MS later. */
  const queueLiveLog = useCallback((entry: LogEntry) => {
    if (gapWaitingRef.current) {
      gapWaitingRef.current.push(entry);
      return;
    }
    incomingBufferRef.current.push(entry);

    if (incomingBufferRef.current.length >= PAGE_SIZE) {
      if (flushTimerRef.current !== null) {
        clearTimeout(flushTimerRef.current);
        flushTimerRef.current = null;
      }
      flushIncomingLogs();
    } else if (flushTimerRef.current === null) {
      flushTimerRef.current = setTimeout(() => {
        flushTimerRef.current = null;
        flushIncomingLogs();
      }, BATCH_FLUSH_INTERVAL_MS);
    }
  }, [flushIncomingLogs]);

  /**
   * Drops live logs not yet flushed, for a stream that closed (a hidden tab, a reconnect). Held rows stay:
   * they belong to the current filters and are already counted in the "N new" banner, and a touch screen
   * holds every row while paused, so dropping them would leave a gap the banner had counted.
   */
  const dropQueuedLiveLogs = useCallback(() => {
    if (flushTimerRef.current !== null) {
      clearTimeout(flushTimerRef.current);
      flushTimerRef.current = null;
    }
    incomingBufferRef.current = [];
    // A gap read cut short is done again when the next stream opens
    if (gapWaitingRef.current) streamGapRef.current = true;
    gapWaitingRef.current = null;
  }, []);

  /** Drops queued and held live logs, for a list that is replaced. */
  const dropPendingLiveLogs = useCallback(() => {
    dropQueuedLiveLogs();
    heldLiveRowsRef.current = [];
    heldRowsDroppedRef.current = false;
  }, [dropQueuedLiveLogs]);

  // In-flight query cancellation / stale response guard
  const fetchRequestIdRef = useRef<number>(0);
  // Aborts the in-flight history request when a newer load supersedes it
  const fetchAbortRef = useRef<AbortController | null>(null);
  // Set by applyFiltersNow so the filter effect loads at once, without the search debounce
  const skipSearchDebounceRef = useRef<boolean>(false);
  // Pending debounced reload scheduled by free-text search edits
  const searchDebounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Abort an in-flight history request on unmount
  useEffect(() => () => fetchAbortRef.current?.abort(), []);

  // The newest page replaces the list
  const showFirstPage = useCallback((res: LogListResult) => {
    clearedIdRef.current = 0;
    // Keep newest logs at the top (res.logs is ordered DESC)
    setLogs(prepareRows(res.logs));
    onFirstPage(res, filters);
    onLogsReceived(res.logs);
    historicalOffsetRef.current = res.logs.length;
    setTotalCount(res.total);
    setTotalCapped(Boolean(res.total_capped));
    setQueryFallbackReason(res.query_fallback_reason ?? null);
    patternCursorRef.current = nextPatternCursor(res);
    setPatternScanned(res.pattern_scanned ?? null);
    if (filters.pattern_id != null) {
      setHasMoreLogs(patternCursorRef.current !== null);
    } else if (res.logs.length < PAGE_SIZE || (res.total !== undefined && !res.total_capped && res.logs.length >= res.total)) {
      setHasMoreLogs(false);
    }
    setMissedLogsCount(0);
    selectionAnchor.clear();
    // Auto-scroll to top after initial load
    setTimeout(() => {
      if (parentRef.current && isAutoScrollRef.current) {
        parentRef.current.scrollTop = 0;
      }
    }, 50);
  }, [filters, onFirstPage, onLogsReceived, prepareRows, selectionAnchor]);

  // Load initial logs on mount or on filter apply
  const loadInitialLogs = useCallback(async () => {
    if (searchDebounceTimerRef.current !== null) {
      clearTimeout(searchDebounceTimerRef.current);
      searchDebounceTimerRef.current = null;
    }
    const reqId = ++fetchRequestIdRef.current;
    fetchAbortRef.current?.abort();
    const controller = new AbortController();
    fetchAbortRef.current = controller;
    try {
      setIsLoadingHistory(true);
      historicalOffsetRef.current = 0;
      trimmedRef.current = false;
      reloadOnResumeRef.current = false;
      setLoadError(null);
      setHasMoreLogs(true);
      dropPendingLiveLogs();
      pendingScrollAdjustmentRef.current = 0;

      const res = await fetchLogs({
        ...filters,
        limit: PAGE_SIZE,
        offset: 0,
      }, { signal: controller.signal });

      // Discard stale responses from superseded requests
      if (reqId !== fetchRequestIdRef.current) {
        return;
      }

      showFirstPage(res);
    } catch (err) {
      if (reqId === fetchRequestIdRef.current) {
        console.error('Failed to load initial logs', err);
        setLoadError(err instanceof Error ? err.message : 'Failed to load logs');
        setQueryFallbackReason(null);
      }
    } finally {
      if (reqId === fetchRequestIdRef.current) {
        setIsLoadingHistory(false);
      }
    }
  }, [filters, showFirstPage, dropPendingLiveLogs]);

  /**
   * Adds the logs that arrived while the live stream was paused (a hidden tab). With auto-scroll on
   * the list simply reloads. Scrolled back, the missed logs go through the live path, so the list keeps
   * its place and counts them in the "N new" banner: pages are fetched until one meets a row already
   * listed. If none does, joining them would leave a gap, so they are only counted and the list
   * reloads once auto-scroll resumes. Resolves when done, so the stream can reconnect after it.
   */
  const catchUpPeriodRef = useRef<number>(0);
  const runCatchUp = useCallback(async (): Promise<boolean> => {
    const period = catchUpPeriodRef.current;
    if (isAutoScrollRef.current || logsRef.current.length === 0) {
      await loadInitialLogs();
      return period === catchUpPeriodRef.current;
    }
    const reqId = fetchRequestIdRef.current;
    const listed = new Set([...logsRef.current, ...heldLiveRowsRef.current].map((l) => l.id));
    const missed: LogEntry[] = [];
    const seen = new Set<number>();
    let joined = false;
    try {
      for (let page = 0; page < MAX_CATCH_UP_PAGES && !joined; page += 1) {
        const res = await fetchLogs({
          ...filters,
          limit: PAGE_SIZE,
          offset: page * PAGE_SIZE,
        }, { signal: fetchAbortRef.current?.signal });
        // A filter change or reload while fetching replaced the list
        if (reqId !== fetchRequestIdRef.current) return period === catchUpPeriodRef.current;
        for (const log of res.logs) {
          if (listed.has(log.id)) {
            joined = true;
            break;
          }
          if (!seen.has(log.id)) {
            seen.add(log.id);
            missed.push(log);
          }
        }
        // Fewer than a page: every stored log has been seen
        if (res.logs.length < PAGE_SIZE) joined = true;
      }
    } catch (err) {
      if (reqId === fetchRequestIdRef.current) console.error('Failed to catch up on live logs', err);
      return period === catchUpPeriodRef.current;
    }
    // A later pause has started its own catch-up: these rows are its to add
    if (period !== catchUpPeriodRef.current) return false;
    if (!joined) {
      reloadOnResumeRef.current = true;
      setMissedLogsCount((prev) => prev + missed.length);
      return true;
    }
    // Oldest first, as the stream delivers them
    for (let i = missed.length - 1; i >= 0; i -= 1) queueLiveLog(missed[i]);
    return true;
  }, [filters, loadInitialLogs, logsRef, queueLiveLog]);

  // One catch-up at a time: a back-forward cache restore and the tab turning visible can both ask at
  // once, and two runs would each add the missed logs, listing and counting them twice. A request made
  // while one runs shares its result, but only within one pause: a run still going from an earlier pause
  // (a request that never answers) is left behind, adds nothing if it ends, and resolves to false so
  // callers do not resume the stream in a hidden tab.
  const catchUpRunningRef = useRef<Promise<boolean> | null>(null);
  const startCatchUpPeriod = useCallback(() => {
    catchUpPeriodRef.current += 1;
    catchUpRunningRef.current = null;
  }, []);
  const catchUpLiveLogs = useCallback((): Promise<boolean> => {
    if (catchUpRunningRef.current) return catchUpRunningRef.current;
    const run = runCatchUp().finally(() => {
      streamGapRef.current = true;
      if (catchUpRunningRef.current === run) catchUpRunningRef.current = null;
    });
    catchUpRunningRef.current = run;
    return run;
  }, [runCatchUp]);

  /** Call when the stream has broken: the next opening reads the logs stored meanwhile. */
  const noteStreamBroken = useCallback(() => {
    streamGapRef.current = true;
  }, []);

  /**
   * Call when the stream has opened. After a catch-up or a broken stream, adds the logs stored between
   * the last page or live log and the opening: the server subscribes a stream before answering it, so a log is in the newest page
   * read now or comes over the stream. (A log stamped so far back that the newest page leaves it out
   * is missed.) Logs the stream delivers meanwhile wait, to stay in order, but at most
   * STREAM_GAP_MAX_MS: a slow search must not hold up the live view, so its gap stays unread.
   */
  const fillStreamGap = useCallback(async () => {
    if (!streamGapRef.current) return;
    streamGapRef.current = false;
    // The catch-up could not join the list, which reloads once auto-scroll resumes
    if (reloadOnResumeRef.current) return;
    // A stream that broke during an earlier read, and is open again, keeps the logs that wait on it
    const waiting: LogEntry[] = [...(gapWaitingRef.current ?? [])];
    gapWaitingRef.current = waiting;
    const reqId = fetchRequestIdRef.current;
    // Ids rise in the order logs are stored, so older rows (some cleared from the screen) are left out
    const newestId = [...logsRef.current, ...heldLiveRowsRef.current, ...incomingBufferRef.current]
      .reduce((max, l) => Math.max(max, l.id), clearedIdRef.current);
    let newest: LogListResult | null = null;
    let missed: LogEntry[] = [];
    let joined = true;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), STREAM_GAP_MAX_MS);
    try {
      const res = await fetchLogs({ ...filters, limit: PAGE_SIZE, offset: 0 }, { signal: controller.signal });
      newest = res;
      missed = res.logs.filter((l) => l.id > newestId);
      joined = res.logs.length < PAGE_SIZE || missed.length < res.logs.length;
    } catch (err) {
      if (reqId === fetchRequestIdRef.current) console.error('Failed to read the logs missed before the live stream opened', err);
    } finally {
      clearTimeout(timer);
    }
    // The stream closed or the list was replaced meanwhile
    if (gapWaitingRef.current !== waiting) return;
    gapWaitingRef.current = null;
    // A list still loading when this read began may hold some of these by now
    const listed = new Set([...logsRef.current, ...heldLiveRowsRef.current, ...incomingBufferRef.current].map((l) => l.id));
    const streamed = waiting.filter((l) => !listed.has(l.id));
    const streamedIds = new Set(streamed.map((l) => l.id));
    missed = missed.filter((l) => !listed.has(l.id) && !streamedIds.has(l.id));
    if (!joined) {
      // A page or more arrived: joining it could leave a gap, so the page replaces the list now, or the
      // list reloads once auto-scroll resumes
      if (isAutoScrollRef.current && newest) {
        const pageIds = new Set(newest.logs.map((l) => l.id));
        dropQueuedLiveLogs();
        // A history page still loading no longer follows the list
        if (isLoadingMoreRef.current) trimmedRef.current = true;
        showFirstPage(newest);
        waiting.filter((l) => !pageIds.has(l.id)).forEach(queueLiveLog);
        return;
      }
      reloadOnResumeRef.current = true;
      setMissedLogsCount((prev) => prev + missed.length);
      missed = [];
    }
    for (let i = missed.length - 1; i >= 0; i -= 1) {
      queueLiveLog(missed[i]);
    }
    streamed.forEach(queueLiveLog);
  }, [filters, showFirstPage, dropQueuedLiveLogs, logsRef, queueLiveLog]);

  // Logs missed during a stream pause that could not join the list: reload once auto-scroll resumes
  useEffect(() => {
    if (!autoScroll || !reloadOnResumeRef.current) return;
    reloadOnResumeRef.current = false;
    loadInitialLogs();
  }, [autoScroll, loadInitialLogs]);

  const loadMoreLogs = useCallback(async () => {
    if (isLoadingMoreRef.current || !hasMoreLogs || isLoadingHistory) return;
    if (logsRef.current.length >= (isAutoScrollRef.current ? LIVE_BUFFER_SIZE : SCROLLBACK_BUFFER_SIZE)) return;
    isLoadingMoreRef.current = true;
    setIsLoadingMore(true);
    const reqId = fetchRequestIdRef.current;
    try {
      const currentOffset = historicalOffsetRef.current;
      const patternMode = filters.pattern_id != null;
      const lastRow = logsRef.current[logsRef.current.length - 1];
      if (trimmedRef.current && lastRow) patternCursorRef.current = { ts: lastRow.timestamp, id: lastRow.id };
      trimmedRef.current = false;
      const cursor = patternCursorRef.current;
      if (patternMode && cursor === null) {
        setHasMoreLogs(false);
        return;
      }
      const res = await fetchLogs(
        patternMode && cursor
          ? { ...filters, limit: PAGE_SIZE, before_ts: cursor.ts, before_id: cursor.id }
          : { ...filters, limit: PAGE_SIZE, offset: currentOffset },
        { signal: fetchAbortRef.current?.signal },
      );

      // Discard stale responses if filter changed while loading more, or if the list was trimmed: this
      // page no longer follows its last row
      if (reqId !== fetchRequestIdRef.current || trimmedRef.current) {
        return;
      }

      historicalOffsetRef.current = currentOffset + res.logs.length;
      if (patternMode) {
        // A page from a cursor counts only its own matches: add the rows already listed
        setTotalCount(currentOffset + res.total);
        setTotalCapped(Boolean(res.total_capped));
        patternCursorRef.current = nextPatternCursor(res);
        setPatternScanned(res.pattern_scanned ?? null);
        setHasMoreLogs(patternCursorRef.current !== null);
      } else {
        if (res.total !== undefined) {
          setTotalCount(res.total);
          setTotalCapped(Boolean(res.total_capped));
        }
        if (res.logs.length < PAGE_SIZE || (res.total !== undefined && !res.total_capped && historicalOffsetRef.current >= res.total)) {
          setHasMoreLogs(false);
        }
      }
      if (res.logs.length > 0) {
        onLogsReceived(res.logs);
        const preparedLogs = prepareRows(res.logs);
        setLogs((prev) => {
          const existingIds = new Set(prev.map((l) => l.id));
          const uniqueIncoming = preparedLogs.filter((l) => !existingIds.has(l.id));
          if (uniqueIncoming.length === 0 && res.logs.length > 0) {
            if (res.logs.length < PAGE_SIZE) {
              setHasMoreLogs(false);
            }
            return prev;
          }
          return [...prev, ...uniqueIncoming];
        });
      }
    } catch (err) {
      if (reqId === fetchRequestIdRef.current) {
        console.error('Failed to load more historical logs', err);
      }
    } finally {
      isLoadingMoreRef.current = false;
      setIsLoadingMore(false);
    }
  }, [filters, hasMoreLogs, isLoadingHistory, onLogsReceived, prepareRows, logsRef]);

  // Reload on filter changes. Free-text query edits are debounced so search-as-you-type does not
  // dispatch a backend FTS query per keystroke (superseded queries keep running server-side);
  // structured filter changes (host, app, severity, time) reload immediately.
  const previousQueryRef = useRef<string | undefined>(filters.query);
  useEffect(() => {
    const queryChanged = previousQueryRef.current !== filters.query;
    previousQueryRef.current = filters.query;
    const skipDebounce = skipSearchDebounceRef.current;
    skipSearchDebounceRef.current = false;
    if (!queryChanged || skipDebounce) {
      loadInitialLogs();
      return;
    }
    searchDebounceTimerRef.current = setTimeout(() => {
      searchDebounceTimerRef.current = null;
      loadInitialLogs();
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      if (searchDebounceTimerRef.current !== null) {
        clearTimeout(searchDebounceTimerRef.current);
        searchDebounceTimerRef.current = null;
      }
    };
  }, [loadInitialLogs, filters.query]);

  /** The next filter change loads at once, even a search edit (a saved view is applied whole). */
  const applyFiltersNow = useCallback(() => {
    skipSearchDebounceRef.current = true;
  }, []);

  const endResumingToTop = useCallback(() => {
    resumingToTopRef.current = false;
    if (resumingToTopTimerRef.current !== null) {
      clearTimeout(resumingToTopTimerRef.current);
      resumingToTopTimerRef.current = null;
    }
  }, []);

  /** Pauses auto-scroll at once (the ref too), for a scroll down or a cursor move. */
  const pauseAutoScroll = useCallback(() => {
    if (isAutoScrollRef.current) {
      isAutoScrollRef.current = false;
      setAutoScroll(false);
    }
  }, []);

  /** Turns auto-scroll back on and scrolls to the top: smoothly, or at once for a reset. */
  const scrollToTopLive = useCallback((behavior: 'smooth' | 'instant') => {
    isAutoScrollRef.current = true;
    setAutoScroll(true);
    setMissedLogsCount(0);
    pendingScrollAdjustmentRef.current = 0;
    if (parentRef.current) {
      if (typeof parentRef.current.scrollTo === 'function') {
        parentRef.current.scrollTo({ top: 0, behavior: behavior as ScrollBehavior });
      } else {
        parentRef.current.scrollTop = 0;
      }
    }
  }, []);

  const resumeAutoScroll = useCallback(() => {
    // The smooth scroll up passes through positions that would otherwise pause auto-scroll again, and
    // a paused batch would then write scrollTop, which stops the scroll short of the top
    endResumingToTop();
    resumingToTopRef.current = true;
    // In case the scroll never reaches the top (the user takes over, or the browser cuts it short)
    resumingToTopTimerRef.current = setTimeout(endResumingToTop, RESUME_SCROLL_MAX_MS);
    scrollToTopLive('smooth');
  }, [endResumingToTop, scrollToTopLive]);

  /** Adds logs fetched around one (the drawer's context) in time order. */
  const mergeRows = useCallback((entries: LogEntry[]) => {
    setLogs((prev) => mergeRowsInTimeOrder(prev, entries, prepareRows));
  }, [prepareRows]);

  /** Takes deleted logs out of the list and the total. */
  const removeRows = useCallback((ids: Set<number>) => {
    setLogs((prev) => prev.filter((l) => !ids.has(l.id)));
    setTotalCount((prev) => (prev === null ? prev : Math.max(0, prev - ids.size)));
  }, []);

  /** Shows the rows already in the list with newly loaded aliases (the first page may predate them). */
  const reapplyRowAliases = useCallback((aliases: Record<string, string>, dockerAliases: Set<string>) => {
    setLogs((prev) => reapplyAliases(prev, aliases, dockerAliases));
  }, []);

  /** Gives Docker rows their Docker host name back once the former Docker aliases are known. */
  const restoreRowDockerAliases = useCallback((dockerAliases: Set<string>) => {
    setLogs((prev) => restoreDockerAliases(prev, dockerAliases));
  }, []);

  /** Renames the hosts of the rows already in the list. */
  const remapRows = useCallback((remap: (log: ProcessedLogEntry) => ProcessedLogEntry) => {
    setLogs((prev) => prev.map(remap));
  }, []);

  /** Empties the screen buffer; the logs stay stored. */
  const clear = useCallback(() => {
    fetchRequestIdRef.current += 1;
    fetchAbortRef.current?.abort();
    // Not left aborted: a later catch-up would fail at once
    fetchAbortRef.current = null;
    clearedIdRef.current = [...logsRef.current, ...heldLiveRowsRef.current, ...incomingBufferRef.current, ...(gapWaitingRef.current ?? [])]
      .reduce((max, l) => Math.max(max, l.id), clearedIdRef.current);
    dropPendingLiveLogs();
    reloadOnResumeRef.current = false;
    pendingScrollAdjustmentRef.current = 0;
    setLogs([]);
    setMissedLogsCount(0);
    setHasMoreLogs(false);
    setTotalCount(0);
    setTotalCapped(false);
    setQueryFallbackReason(null);
    patternCursorRef.current = null;
    setPatternScanned(null);
  }, [dropPendingLiveLogs, logsRef]);

  return {
    logs,
    autoScroll,
    setAutoScroll,
    missedLogsCount,
    setMissedLogsCount,
    isLoadingHistory,
    isLoadingMore,
    hasMoreLogs,
    loadError,
    totalCount,
    totalCapped,
    queryFallbackReason,
    patternScanned,
    parentRef,
    isAutoScrollRef,
    isTouchingRef,
    isLoadingMoreRef,
    anchoredScrollTopRef,
    resumingToTopRef,
    loadInitialLogs,
    catchUpLiveLogs,
    startCatchUpPeriod,
    fillStreamGap,
    noteStreamBroken,
    loadMoreLogs,
    applyFiltersNow,
    queueLiveLog,
    dropPendingLiveLogs,
    dropQueuedLiveLogs,
    noteScrollActivity,
    endResumingToTop,
    pauseAutoScroll,
    resumeAutoScroll,
    scrollToTopLive,
    mergeRows,
    removeRows,
    reapplyRowAliases,
    restoreRowDockerAliases,
    remapRows,
    clear,
  };
}

import { useCallback, useEffect, useMemo, useState } from 'react';
import type React from 'react';
import { readBrowserPref, removeBrowserPref, writeBrowserPref } from '../../utils/browserPrefs.ts';
import { MAX_COLUMN_WIDTH } from './useColumnWidths.ts';

/** The desktop Patterns columns that can be resized; Severity, Pattern (1fr), and Actions keep their rules. */
export type PatternResizableColumn = 'host' | 'app' | 'activity' | 'count' | 'firstSeen' | 'lastSeen';
export const PATTERN_RESIZABLE_COLUMNS: PatternResizableColumn[] = [
  'host',
  'app',
  'activity',
  'count',
  'firstSeen',
  'lastSeen',
];

export type PatternColumnWidths = Record<PatternResizableColumn, number>;

export const DEFAULT_PATTERN_COLUMN_WIDTHS: PatternColumnWidths = {
  host: 130,
  app: 130,
  activity: 108,
  count: 84,
  firstSeen: 156,
  lastSeen: 156,
};

/** Narrowest each column gets: room for its heading (11 px monospace), sparkline, and the handle beside it. */
export const MIN_PATTERN_COLUMN_WIDTHS: PatternColumnWidths = {
  host: 72,
  app: 112,
  activity: 108,
  count: 64,
  firstSeen: 92,
  lastSeen: 92,
};

/** Narrowest the pattern template column is left by the resizable columns. */
export const MIN_PATTERN_WIDTH = 160;

// Severity 72, actions 112, and 24 px side padding
const FIXED_WIDTH = 72 + 112 + 24;

const STORAGE_KEY = 'patterns.columnWidths.v1';

/** The CSS variable that holds each column's width on the box around the header and the rows. */
export const PATTERN_COLUMN_VARS: Record<PatternResizableColumn, string> = {
  host: '--pat-col-host',
  app: '--pat-col-app',
  activity: '--pat-col-activity',
  count: '--pat-col-count',
  firstSeen: '--pat-col-first-seen',
  lastSeen: '--pat-col-last-seen',
};

/** Shared grid template for the desktop Patterns header and rows. */
export const PATTERN_GRID_COLS =
  'grid-cols-[72px_var(--pat-col-host,130px)_var(--pat-col-app,130px)_1fr_var(--pat-col-activity,108px)_var(--pat-col-count,84px)_var(--pat-col-first-seen,156px)_var(--pat-col-last-seen,156px)_112px]';

/** Stored widths, each a whole number within its column's limits; null for anything else. */
export function parseStoredPatternWidths(value: unknown): Partial<PatternColumnWidths> | null {
  if (!value || typeof value !== 'object') return null;
  const out: Partial<PatternColumnWidths> = {};
  for (const col of PATTERN_RESIZABLE_COLUMNS) {
    const w = (value as Record<string, unknown>)[col];
    if (typeof w === 'number' && Number.isFinite(w) && w >= MIN_PATTERN_COLUMN_WIDTHS[col] && w <= MAX_COLUMN_WIDTH) {
      out[col] = Math.round(w);
    }
  }
  return Object.keys(out).length > 0 ? out : null;
}

/**
 * The widths that fit a header of rowWidth px: wanted widths, each within its own limits, then
 * narrowed from the last column back (app, host) to no less than their minimums until the
 * pattern column keeps MIN_PATTERN_WIDTH. rowWidth 0 (not measured yet) applies only the limits.
 */
export function fitPatternColumnWidths(wanted: PatternColumnWidths, rowWidth: number): PatternColumnWidths {
  const fitted = { ...wanted };
  for (const col of PATTERN_RESIZABLE_COLUMNS) {
    fitted[col] = Math.min(MAX_COLUMN_WIDTH, Math.max(MIN_PATTERN_COLUMN_WIDTHS[col], Math.round(fitted[col])));
  }
  if (rowWidth <= 0) return fitted;
  const room = rowWidth - FIXED_WIDTH - MIN_PATTERN_WIDTH;
  let over = PATTERN_RESIZABLE_COLUMNS.reduce((sum, col) => sum + fitted[col], 0) - room;
  for (const col of [...PATTERN_RESIZABLE_COLUMNS].reverse()) {
    if (over <= 0) break;
    const give = Math.min(over, fitted[col] - MIN_PATTERN_COLUMN_WIDTHS[col]);
    fitted[col] -= give;
    over -= give;
  }
  return fitted;
}

/** The widest col can be made now, with the other columns as they are. */
export function maxPatternColumnWidth(col: PatternResizableColumn, widths: PatternColumnWidths, rowWidth: number): number {
  if (rowWidth <= 0) return MAX_COLUMN_WIDTH;
  const others = PATTERN_RESIZABLE_COLUMNS.filter((c) => c !== col).reduce((sum, c) => sum + widths[c], 0);
  const room = rowWidth - FIXED_WIDTH - MIN_PATTERN_WIDTH - others;
  return Math.max(MIN_PATTERN_COLUMN_WIDTHS[col], Math.min(MAX_COLUMN_WIDTH, room));
}

/**
 * The Patterns table's column widths: remembered by this browser, fitted to the header's width,
 * and applied as CSS variables (styleVars) on varsRef's element so dragging restyles one element
 * without re-rendering every row.
 */
export function usePatternColumnWidths(varsRef: React.RefObject<HTMLElement | null>) {
  const [wanted, setWanted] = useState<PatternColumnWidths>(() => ({
    ...DEFAULT_PATTERN_COLUMN_WIDTHS,
    ...(readBrowserPref(STORAGE_KEY, parseStoredPatternWidths) ?? {}),
  }));
  const [rowWidth, setRowWidth] = useState(0);

  const [header, headerRef] = useState<HTMLElement | null>(null);
  useEffect(() => {
    if (!header || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver((entries) => setRowWidth(Math.round(entries[0].contentRect.width + 24)));
    observer.observe(header);
    return () => observer.disconnect();
  }, [header]);

  const widths = useMemo(() => fitPatternColumnWidths(wanted, rowWidth), [wanted, rowWidth]);

  const styleVars = useMemo(
    () =>
      Object.fromEntries(PATTERN_RESIZABLE_COLUMNS.map((col) => [PATTERN_COLUMN_VARS[col], `${widths[col]}px`])) as React.CSSProperties,
    [widths],
  );

  const bounds = useCallback(
    (col: PatternResizableColumn) => ({
      min: MIN_PATTERN_COLUMN_WIDTHS[col],
      max: maxPatternColumnWidth(col, widths, rowWidth),
    }),
    [widths, rowWidth],
  );

  const clampTo = useCallback(
    (col: PatternResizableColumn, px: number) => {
      const { min, max } = bounds(col);
      return Math.min(max, Math.max(min, Math.round(px)));
    },
    [bounds],
  );

  /** Shows col at px (clamped) without a React render; returns the width applied. */
  const preview = useCallback(
    (col: PatternResizableColumn, px: number) => {
      const w = clampTo(col, px);
      varsRef.current?.style.setProperty(PATTERN_COLUMN_VARS[col], `${w}px`);
      return w;
    },
    [clampTo, varsRef],
  );

  const save = (next: PatternColumnWidths) => {
    if (PATTERN_RESIZABLE_COLUMNS.every((c) => next[c] === DEFAULT_PATTERN_COLUMN_WIDTHS[c])) removeBrowserPref(STORAGE_KEY);
    else writeBrowserPref(STORAGE_KEY, next);
  };

  /** Keeps col at px (clamped) and remembers it. */
  const commit = useCallback(
    (col: PatternResizableColumn, px: number) => {
      const w = clampTo(col, px);
      setWanted((prev) => {
        const next = { ...prev, [col]: w };
        save(next);
        return next;
      });
    },
    [clampTo],
  );

  /** Puts one column, or every column, back to its default width. */
  const reset = useCallback((col?: PatternResizableColumn) => {
    setWanted((prev) => {
      const next = col ? { ...prev, [col]: DEFAULT_PATTERN_COLUMN_WIDTHS[col] } : { ...DEFAULT_PATTERN_COLUMN_WIDTHS };
      save(next);
      return next;
    });
  }, []);

  const changed = PATTERN_RESIZABLE_COLUMNS.some((c) => wanted[c] !== DEFAULT_PATTERN_COLUMN_WIDTHS[c]);

  return { headerRef, widths, styleVars, bounds, preview, commit, reset, changed };
}

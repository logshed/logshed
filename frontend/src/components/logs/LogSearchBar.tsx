import React, { useState, useMemo, useEffect, useCallback, useRef, useId } from 'react';
import { Search, RotateCcw, X, SlidersHorizontal, CircleHelp, Layers, List } from 'lucide-react';
import { LogFilterParams, SavedView } from '../../types.ts';
import { MultiSelectDropdown } from '../common/MultiSelectDropdown.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { SlideOver } from '../common/SlideOver.tsx';
import { SEVERITIES } from '../common/SeverityBadge.tsx';
import { moreSevereLabel, compactMoreSevereLabel } from '../../utils/severityLabels.ts';
import {
  toLocalDatetimeInputString,
  fromLocalDatetimeInputString,
  startOfTodayIso,
  timeInputZoneLabel,
} from '../../utils/formatters.ts';
import { hostFilterList, appFilterList, withHosts, withApps, excludedHostList, excludedAppList } from '../../utils/filters.ts';
import { SavedViewsMenu, SaveViewModal } from './SavedViewsMenu.tsx';
import { SavedViewsState, useSavedViews, findActiveView } from './useSavedViews.ts';
import { Button } from '../common/Button.tsx';
import { FilterPill } from '../common/FilterPill.tsx';
import { ToolbarToggle } from '../common/ToolbarToggle.tsx';
import { TextField } from '../common/Field.tsx';
import { SegmentedControl } from '../common/SegmentedControl.tsx';
import { openDialogCount } from '../../utils/dialogStack.ts';
import { Tooltip } from '../common/Tooltip.tsx';

// Time presets are stored as relative values (the backend resolves them at query time), so a saved
// view or shared link keeps meaning "the last hour" instead of freezing the moment it was made.
const TIME_PRESET_MS: Record<string, number> = {
  '15m': 15 * 60 * 1000,
  '1h': 60 * 60 * 1000,
  '6h': 6 * 60 * 60 * 1000,
  '24h': 24 * 60 * 60 * 1000,
  '7d': 7 * 24 * 60 * 60 * 1000,
};

/** Note for a host or app list the facets endpoint capped; the limit comes from the response. */
function facetsNote(kind: 'hosts' | 'apps', limit?: number): string {
  const shown = limit ? `the first ${limit}` : 'only some';
  return `Showing ${shown} ${kind}. Type a name, then choose Add to add others.`;
}

export const SEARCH_PLACEHOLDER = 'Search logs, e.g. "disk full", error OR timeout, app:nginx';

/** The search syntax listed in the help popover; each entry works in the history search. */
export const SEARCH_SYNTAX_HELP: { example: string; text: string }[] = [
  { example: 'disk time', text: 'Every word must match, as the start of a word (time finds timeout).' },
  { example: 'io*', text: 'A word of one or two letters matches only that word; add * to match the start of longer ones.' },
  { example: '"exact phrase"', text: 'The words in this order.' },
  { example: 'error OR timeout', text: 'Either word.' },
  { example: 'auth NOT cron', text: 'The first word without the second (NOT needs a word before it). OR and NOT work in any case.' },
  { example: '(error OR timeout) app:sshd', text: 'Brackets group words: here, either word, from sshd.' },
  { example: 'app:nginx', text: 'App or container name.' },
  { example: 'host:pve-node2', text: 'Host name (host alias).' },
  { example: 'msg:"disk full"', text: 'Message text only.' },
];

/** Keyboard shortcuts listed under search syntax in the help popover. */
export const CONSOLE_SHORTCUTS_HELP: { keys: string; text: string }[] = [
  { keys: '/', text: 'Focus the search box.' },
  { keys: 'Up / Down', text: 'Move between log rows (Page Up/Down, Home, End).' },
  { keys: 'Space', text: 'Select row (Shift+Space for a range).' },
  { keys: 'Enter', text: 'Open the focused log.' },
  { keys: 'Esc', text: 'Close an open dialog, drawer or selection.' },
];

// 'since_midnight' is a relative preset too: the backend resolves it as 00:00 today in the server
// time zone, the zone the UI shows times in.
const SINCE_MIDNIGHT = 'since_midnight';
const isTimePreset = (from?: string): from is string =>
  Boolean(from) && (from === SINCE_MIDNIGHT || Object.prototype.hasOwnProperty.call(TIME_PRESET_MS, from as string));

/**
 * The match count beside the search bar. A capped count is 1,000+, except under a pattern filter,
 * where the total is the logs found so far and more may follow (they are read a page at a time).
 */
function countLabel(total: number, capped: boolean, patternFiltered: boolean): string {
  if (capped) return patternFiltered ? `${total.toLocaleString()}+ logs` : '1,000+ logs';
  return `${total.toLocaleString()} log${total === 1 ? '' : 's'}`;
}

function countTooltip(total: number, capped: boolean, patternFiltered: boolean): string {
  if (capped && patternFiltered) return `${total.toLocaleString()} logs of this pattern found so far, more as you scroll`;
  if (capped) return 'Results capped at 1,000+ records';
  return `${total.toLocaleString()} ${total === 1 ? 'log' : 'logs'} matched`;
}

/** The time preset matching the filters: 'all', a relative preset such as '1h', or 'custom' for absolute bounds. */
export function deriveTimePreset(from?: string, to?: string): string {
  if (!from && !to) return 'all';
  if (from && !to && isTimePreset(from)) return from;
  return 'custom';
}

/**
 * Which single-value controls are filtering. The Reset count and the highlighted controls both read
 * this, so they cannot disagree. Time is active for any preset but All Time, or a From or To date.
 */
export function activeFilterControls(filters: LogFilterParams, timePreset: string) {
  return {
    query: Boolean(filters.query && filters.query.trim()),
    severity: filters.severity_max !== undefined && filters.severity_max !== null,
    time: timePreset !== 'all' || Boolean(filters.from) || Boolean(filters.to),
    pattern: filters.pattern_id !== undefined && filters.pattern_id !== null,
  };
}

// Severity choices: the toolbar button shows the compact wording ("Error or worse") while the
// open dropdown and phone panel show the full wording ("Error (3) and more severe").
const compactSeverityOptions: SelectOption[] = [
  { value: '', label: 'All Severities' },
  ...SEVERITIES.map((s) => ({
    value: String(s.value),
    label: moreSevereLabel(s.value),
    triggerLabel: compactMoreSevereLabel(s.value),
  })),
];
const severityOptions: SelectOption[] = [
  { value: '', label: 'All Severities' },
  ...SEVERITIES.map((s) => ({ value: String(s.value), label: moreSevereLabel(s.value) })),
];

/** Time presets; the last one shows the From and To fields. */
const timeOptions = (customLabel: string): SelectOption[] => [
  { value: 'all', label: 'All Time' },
  { value: '15m', label: 'Last 15m' },
  { value: '1h', label: 'Last 1h' },
  { value: '6h', label: 'Last 6h' },
  { value: '24h', label: 'Last 24h' },
  { value: '7d', label: 'Last 7d' },
  { value: SINCE_MIDNIGHT, label: 'Today' },
  { value: 'custom', label: customLabel },
];

// The active border of the filter dropdowns (dropdownStyles.ts), reused for the search box and the
// custom time fields.
/** How long the search help stays open after a hovering pointer leaves '?' or the popover: time to cross the gap between them. */
const HELP_HOVER_CLOSE_DELAY_MS = 200;
/** How long a mouse rests on '?' before the search help opens: a pointer passing over it (to the clear button) opens nothing. */
const HELP_HOVER_OPEN_DELAY_MS = 150;
const ACTIVE_BORDER = 'border-accent-600/60';
const IDLE_BORDER = 'border-line';

interface LogSearchBarProps {
  filters: LogFilterParams;
  onFilterChange: (filters: LogFilterParams) => void;
  onSearch: () => void;
  onReset: () => void;
  availableSources?: string[];
  availableApps?: string[];
  onApplySavedView?: (filters: LogFilterParams) => void;
  /**
   * Saved views shared with the Quick Filters bar (from useSavedViews). Without it the search bar
   * loads its own list.
   */
  savedViews?: SavedViewsState;
  totalCount?: number;
  totalCapped?: boolean;
  /** Plain-English reason when the search query fell back to plain words, or null/undefined. */
  queryFallbackReason?: string | null;
  /** True when the host and app lists were capped by the facets endpoint. */
  facetsTruncated?: boolean;
  /** Most entries the facets endpoint returns per list (its `limit` field). */
  facetsLimit?: number;
  /**
   * Shown after the Filters button on the second line on phones, which then becomes a compact toolbar
   * band (the Console passes its quick filters and stream controls). The count and Reset then go on a
   * filter row under it, shown while filters are set.
   */
  mobileToolbar?: React.ReactNode;
  /** The server time zone: custom From and To times are read and shown on its clock, as every log time is. */
  timeZone?: string;
  /** True on phones (< 768 px): moves the Logs/Patterns toggle onto the search row and drops the Search button. */
  isMobile?: boolean;
  /** Console view mode: raw log list or grouped patterns. */
  viewMode?: 'logs' | 'patterns';
  onChangeViewMode?: (mode: 'logs' | 'patterns') => void;
  resetSignal?: number;
}

export const LogSearchBar: React.FC<LogSearchBarProps> = React.memo(({
  filters,
  onFilterChange,
  onSearch,
  onReset,
  availableSources = [],
  availableApps = [],
  onApplySavedView,
  savedViews: sharedSavedViews,
  totalCount,
  totalCapped = false,
  queryFallbackReason = null,
  facetsTruncated = false,
  facetsLimit,
  mobileToolbar,
  timeZone,
  isMobile = false,
  viewMode = 'logs',
  onChangeViewMode,
  resetSignal,
}) => {
  const fieldId = useId();
  // The selected preset follows the filters (saved views, links, Reset); "Custom" chosen before any
  // bounds are entered is the only local choice.
  const [customTimeRequested, setCustomTimeRequested] = useState<boolean>(false);
  const derivedTimePreset = deriveTimePreset(filters.from, filters.to);
  const patternFiltered = filters.pattern_id !== undefined && filters.pattern_id !== null;
  const timePreset = customTimeRequested ? 'custom' : derivedTimePreset;
  const showCustomTime = timePreset === 'custom';
  useEffect(() => {
    if (derivedTimePreset !== 'all' && derivedTimePreset !== 'custom') setCustomTimeRequested(false);
  }, [derivedTimePreset]);
  const [isMobileDrawerOpen, setIsMobileDrawerOpen] = useState<boolean>(false);
  const [isSaveModalOpen, setIsSaveModalOpen] = useState<boolean>(false);
  const lastResetSignalRef = useRef<number>(resetSignal ?? 0);
  useEffect(() => {
    if (resetSignal === undefined || resetSignal === lastResetSignalRef.current) return;
    lastResetSignalRef.current = resetSignal;
    setCustomTimeRequested(false);
    setIsMobileDrawerOpen(false);
  }, [resetSignal]);

  const ownSavedViews = useSavedViews(!sharedSavedViews);
  const savedViewsState = sharedSavedViews ?? ownSavedViews;
  const { views: savedViews, isLoading: isViewsLoading, error: viewsError } = savedViewsState;
  const { togglePin, deleteView, renameView, createView } = savedViewsState;
  const activeView = useMemo(() => findActiveView(savedViews, filters), [savedViews, filters]);

  const handleTogglePin = useCallback((e: React.MouseEvent, view: SavedView) => {
    e.stopPropagation();
    void togglePin(view);
  }, [togglePin]);

  const handleDeleteSavedView = useCallback((e: React.MouseEvent, viewId: number) => {
    e.stopPropagation();
    void deleteView(viewId);
  }, [deleteView]);

  const handleRenameView = useCallback(async (view: SavedView, name: string) => {
    await renameView(view.id, name);
  }, [renameView]);

  const handleSaveViewSubmit = useCallback(async (name: string, isPinned: boolean) => {
    await createView(name, filters, isPinned);
  }, [createView, filters]);

  // Search syntax help popover. A mouse resting on '?' for a moment opens it ('hover') until the pointer leaves both '?'
  // and the popover; a click, tap or Enter pins it open ('pinned') until Esc, a click outside, '?' again or
  // focus leaving it.
  const [helpMode, setHelpMode] = useState<'closed' | 'hover' | 'pinned'>('closed');
  const isHelpOpen = helpMode !== 'closed';
  const helpRef = useRef<HTMLDivElement>(null);
  const helpButtonRef = useRef<HTMLButtonElement>(null);
  // The pending hover change: opening after the pointer rests on '?', or closing after it leaves
  const helpCloseTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Set when the popover closes under a resting pointer, so it does not reopen at once: cleared when the pointer leaves '?'
  const helpHoverBlocked = useRef<boolean>(false);
  const cancelHelpClose = useCallback(() => {
    if (helpCloseTimer.current !== null) {
      clearTimeout(helpCloseTimer.current);
      helpCloseTimer.current = null;
    }
  }, []);
  useEffect(() => cancelHelpClose, [cancelHelpClose]);
  const closeHelp = useCallback(() => {
    cancelHelpClose();
    setHelpMode('closed');
  }, [cancelHelpClose]);
  const handleHelpPointerEnter = useCallback((e: React.PointerEvent) => {
    if (e.pointerType !== 'mouse') return;
    cancelHelpClose();
    if (e.currentTarget !== helpButtonRef.current || helpHoverBlocked.current) return;
    helpCloseTimer.current = setTimeout(() => {
      helpCloseTimer.current = null;
      setHelpMode((mode) => (mode === 'closed' ? 'hover' : mode));
    }, HELP_HOVER_OPEN_DELAY_MS);
  }, [cancelHelpClose]);
  const handleHelpPointerLeave = useCallback((e: React.PointerEvent) => {
    if (e.pointerType !== 'mouse') return;
    if (e.currentTarget === helpButtonRef.current) helpHoverBlocked.current = false;
    cancelHelpClose();
    // A short grace, so the pointer can cross the gap between '?' and the popover
    helpCloseTimer.current = setTimeout(() => {
      helpCloseTimer.current = null;
      setHelpMode((mode) => (mode === 'hover' ? 'closed' : mode));
    }, HELP_HOVER_CLOSE_DELAY_MS);
  }, [cancelHelpClose]);
  const searchInputRef = useRef<HTMLInputElement>(null);

  // Press '/' outside form fields and dialogs to jump straight to the search box
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      if (openDialogCount() > 0) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) return;
      e.preventDefault();
      searchInputRef.current?.focus();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);
  useEffect(() => {
    if (!isHelpOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        helpHoverBlocked.current = helpButtonRef.current?.matches(':hover') ?? false;
        closeHelp();
        // Focus goes back to '?' from a popover opened with it; one opened by hovering leaves focus where it is
        if (helpMode === 'pinned') helpButtonRef.current?.focus();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isHelpOpen, helpMode, closeHelp]);
  const handleHelpBlur = useCallback((e: React.FocusEvent<HTMLDivElement>) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) closeHelp();
  }, [closeHelp]);

  const activeSources = useMemo(() => hostFilterList(filters), [filters]);
  const activeApps = useMemo(() => appFilterList(filters), [filters]);
  const excludedHosts = excludedHostList(filters);
  const excludedApps = excludedAppList(filters);

  const active = activeFilterControls(filters, timePreset);

  // Count active filters to conditionally show Reset button with badge
  const activeFilterCount =
    Number(active.query) +
    Number(active.severity) +
    Number(active.time) +
    Number(active.pattern) +
    activeSources.length +
    activeApps.length +
    Number(excludedHosts.length > 0) +
    Number(excludedApps.length > 0);

  const hasActiveFilters = activeFilterCount > 0;


  const handleTimePresetChange = useCallback((preset: string) => {
    if (preset === 'custom') {
      setCustomTimeRequested(true);
      // Start the pickers from the preset's current window rather than leaving them empty
      if (filters.from === SINCE_MIDNIGHT) {
        // "Today" starts at midnight on the server clock, as the backend reads since_midnight
        onFilterChange({ ...filters, from: startOfTodayIso(timeZone) });
      } else if (filters.from && Object.prototype.hasOwnProperty.call(TIME_PRESET_MS, filters.from)) {
        onFilterChange({
          ...filters,
          from: new Date(Date.now() - TIME_PRESET_MS[filters.from]).toISOString(),
        });
      }
      return;
    }

    setCustomTimeRequested(false);
    if (preset === 'all') {
      onFilterChange({ ...filters, from: undefined, to: undefined });
      return;
    }

    onFilterChange({
      ...filters,
      from: preset,
      to: undefined,
    });
  }, [filters, onFilterChange, timeZone]);

  const severityValue = filters.severity_max !== undefined && filters.severity_max !== null ? String(filters.severity_max) : '';
  const handleSeverityChange = (val: string) =>
    onFilterChange({ ...filters, severity_max: val === '' ? undefined : parseInt(val, 10) });
  const handleClearSeverity = () => onFilterChange({ ...filters, severity_max: undefined });
  const handleClearTime = () => handleTimePresetChange('all');

  // One pill per active filter for the phone filter row, each removing only its own filter
  const filterPills: { key: string; label: string; mono?: boolean; remove: () => void }[] = [];
  if (active.query) {
    const query = (filters.query ?? '').trim();
    // In quotes, unless the query is already a quoted phrase
    const label = /^".*"$/.test(query) ? query : `"${query}"`;
    filterPills.push({ key: 'q', label, mono: true, remove: () => onFilterChange({ ...filters, query: '' }) });
  }
  if (active.severity && filters.severity_max !== undefined && filters.severity_max !== null) {
    filterPills.push({ key: 'sev', label: compactMoreSevereLabel(filters.severity_max), remove: () => onFilterChange({ ...filters, severity_max: undefined }) });
  }
  if (active.time) {
    const preset = timeOptions('Custom range').find((o) => o.value === timePreset);
    filterPills.push({
      key: 'time',
      label: preset && timePreset !== 'custom' ? preset.label : 'Custom range',
      remove: handleClearTime,
    });
  }
  for (const host of activeSources) {
    filterPills.push({ key: `h:${host}`, label: host, mono: true, remove: () => onFilterChange(withHosts(filters, activeSources.filter((h) => h !== host))) });
  }
  for (const app of activeApps) {
    filterPills.push({ key: `a:${app}`, label: app, mono: true, remove: () => onFilterChange(withApps(filters, activeApps.filter((a) => a !== app))) });
  }
  // Hosts or apps left out (Storage Insights' Other row): one chip each, removed whole
  const exclusionPills = [
    { key: 'not-hosts', names: excludedHosts, what: 'hosts', field: 'exclude_sources' as const },
    { key: 'not-apps', names: excludedApps, what: 'apps', field: 'exclude_apps' as const },
  ]
    .filter((x) => x.names.length > 0)
    .map((x) => ({
      key: x.key,
      label: `Not: ${x.names.join(', ')}`,
      title: `Every ${x.what.slice(0, -1)} but ${x.names.join(', ')}`,
      mono: true,
      remove: () => onFilterChange({ ...filters, [x.field]: undefined }),
    }));
  filterPills.push(...exclusionPills);

  const handleResetFilters = useCallback(() => {
    setCustomTimeRequested(false);
    onReset();
  }, [onReset]);

  const viewToggle = onChangeViewMode ? (
    <SegmentedControl
      label="Console view"
      data-testid="console-view-toggle"
      items={[
        { value: 'logs', label: 'Logs', icon: <List className="w-3.5 h-3.5" aria-hidden="true" /> },
        { value: 'patterns', label: 'Patterns', icon: <Layers className="w-3.5 h-3.5" aria-hidden="true" /> },
      ]}
      active={viewMode}
      onSelect={onChangeViewMode}
    />
  ) : null;

  return (
    <div className="bg-canvas border-b border-line p-2.5 md:px-3 md:py-1.5 flex flex-col gap-2 md:gap-1.5 select-none text-xs shrink-0">
      {/* Top Row: Search Input & Primary Search Actions. On phones the input and the search
          button get a line of their own, so the query stays readable while typing. */}
      <div className="flex flex-col md:flex-row md:items-center gap-2">
        <div className="flex items-center gap-2 flex-1 min-w-0">
          {/* FTS Search Input */}
          <div className="relative flex-1 min-w-0">
            <TextField
              ref={searchInputRef}
              type="text"
              variant="toolbar"
              active={active.query}
              mono
              value={filters.query || ''}
              onChange={(e) => onFilterChange({ ...filters, query: e.target.value })}
              onKeyDown={(e) => e.key === 'Enter' && onSearch()}
              placeholder={isMobile ? 'Search logs' : SEARCH_PLACEHOLDER}
              aria-label="Search logs"
              enterKeyHint="search"
              data-active={active.query}
              className={`pl-8 ${filters.query ? 'pr-15' : 'pr-8'}`}
            />
            {/* The icon and the two buttons are centred on the input; each button's hit area spans its full height */}
            <Search className="w-3.5 h-3.5 text-fg-subtle absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
            {/* Search syntax help, left of the clear button. The wrapper is not positioned, so the
                popover is placed against the input (full input width on phones), not the icon. */}
            <div ref={helpRef} onBlur={handleHelpBlur}>
              {/* eslint-disable-next-line no-restricted-syntax -- bespoke search-box inner help trigger */}
              <button
                ref={helpButtonRef}
                type="button"
                onClick={() => {
                  cancelHelpClose();
                  // A click on a popover opened by hovering keeps it open; otherwise it toggles
                  setHelpMode((mode) => (mode === 'pinned' ? 'closed' : 'pinned'));
                }}
                onPointerEnter={handleHelpPointerEnter}
                onPointerLeave={handleHelpPointerLeave}
                className={`absolute inset-y-0 ${filters.query ? 'right-7' : 'right-0 rounded-r-sm'} w-7 flex items-center justify-center transition-colors cursor-pointer focus-visible:outline-hidden focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent-500 ${isHelpOpen ? 'text-accent-400' : 'text-fg-subtle hover:text-fg-soft'}`}
                aria-label="Search syntax help"
                aria-expanded={isHelpOpen}
                aria-controls="search-syntax-help"
              >
                <CircleHelp className="w-3.5 h-3.5" />
              </button>
              {/* Only a pinned popover has the click-outside layer: over '?', it would end a hover at once */}
              {helpMode === 'pinned' && (
                <div
                  aria-hidden="true"
                  data-testid="search-syntax-help-backdrop"
                  data-no-pull-refresh
                  className="fixed inset-0 z-40 bg-transparent"
                  onClick={(e) => {
                    e.stopPropagation();
                    // The layer covers '?': a click there closes it, and the pointer resting on '?' must not reopen it
                    const rect = helpButtonRef.current?.getBoundingClientRect();
                    helpHoverBlocked.current = !!rect && e.clientX >= rect.left && e.clientX <= rect.right && e.clientY >= rect.top && e.clientY <= rect.bottom;
                    closeHelp();
                  }}
                />
              )}
              {isHelpOpen && (
                <div
                  id="search-syntax-help"
                  role="dialog"
                  aria-label="Search syntax"
                  tabIndex={-1}
                  onPointerEnter={handleHelpPointerEnter}
                  onPointerLeave={handleHelpPointerLeave}
                  className="absolute inset-x-0 md:left-auto md:w-80 top-full mt-2 max-h-[calc(100dvh-8rem)] overflow-y-auto bg-surface border border-line rounded-md shadow-xl p-3 z-50 font-sans text-xs select-text focus:outline-hidden"
                >
                  <p className="font-semibold text-fg mb-2">Search syntax</p>
                  <ul className="space-y-1.5">
                    {SEARCH_SYNTAX_HELP.map((item) => (
                      <li key={item.example} className="flex flex-col gap-0.5">
                        <code className="font-mono text-accent-300">{item.example}</code>
                        <span className="text-fg-muted leading-snug">{item.text}</span>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-2.5 pt-2.5 border-t border-line-subtle">
                    <p className="font-semibold text-fg mb-1.5">Keyboard shortcuts</p>
                    <ul className="space-y-1">
                      {CONSOLE_SHORTCUTS_HELP.map((item) => (
                        <li key={item.keys} className="flex items-baseline gap-2">
                          <kbd className="font-mono text-[11px] text-accent-300 shrink-0">{item.keys}</kbd>
                          <span className="text-fg-muted leading-snug">{item.text}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}
            </div>
            {filters.query && (
              <Tooltip content="Clear search query">
                {/* eslint-disable-next-line no-restricted-syntax -- bespoke search-box inner clear trigger */}
                <button
                  type="button"
                  onClick={() => onFilterChange({ ...filters, query: '' })}
                  className="absolute inset-y-0 right-0 w-7 flex items-center justify-center rounded-r-sm transition-colors cursor-pointer text-fg-subtle hover:text-fg-soft focus-visible:outline-hidden focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent-500"
                  aria-label="Clear search query"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </Tooltip>
            )}
          </div>

          {/* Desktop: Search now button (filters already apply as they change; Enter does the same).
              Phones omit the button and place the Logs/Patterns toggle here instead. */}
          {isMobile ? (
            viewToggle
          ) : (
            <ToolbarToggle
              density="bar"
              tone="surface"
              onClick={() => onSearch()}
              aria-label="Search now"
              title="Search now (Enter)"
              className="justify-center shrink-0"
            >
              <Search className="w-3.5 h-3.5" />
            </ToolbarToggle>
          )}
        </div>

        {/* Second line on phones: the filters drawer, then the match count and Reset, or with a toolbar
            from the caller that toolbar instead (a compact band, Filters an icon; the count and Reset
            then have the filter row below). */}
        <div
          data-testid="search-bar-mobile-line"
          className={
            mobileToolbar
              ? `-mx-2.5 ${filterPills.length > 0 ? '' : '-mb-2.5'} px-3 py-1.5 bg-surface border-t border-line flex flex-nowrap items-center gap-2 relative overflow-hidden md:contents`
              : 'flex items-center gap-2 md:contents'
          }
        >
          {/* Mobile Filters Drawer Trigger Button */}
          <ToolbarToggle
            density={mobileToolbar ? 'compact' : 'bar'}
            tone={mobileToolbar ? 'raised' : 'surface'}
            onClick={() => setIsMobileDrawerOpen(true)}
            title="Open filters drawer"
            aria-haspopup="dialog"
            className="md:hidden shrink-0"
          >
            {/* Named by its text, count included ("Filters 3 active"), so the name matches what is shown */}
            <SlidersHorizontal className="w-3.5 h-3.5 text-accent-400" aria-hidden="true" />
            <span className={mobileToolbar ? 'sr-only' : ''}>Filters</span>
            {/* No badge on the phone toolbar: it would widen the button and shift the chips beside it,
                and the filter row's pills show each filter; the count is still read */}
            {mobileToolbar && activeFilterCount > 0 && <span className="sr-only">{` ${activeFilterCount} active`}</span>}
            {!mobileToolbar && activeFilterCount > 0 && (
              <span className="bg-accent-700 text-on-fill text-[10px] font-mono px-1.5 py-0.2 rounded-full font-bold leading-none">
                {' '}
                {activeFilterCount}
                <span className="sr-only"> active</span>
              </span>
            )}
          </ToolbarToggle>

          {/* Capped or Matched Count Indicator (on the phone toolbar, in the filter row below instead) */}
          {!mobileToolbar && hasActiveFilters && totalCount !== undefined && totalCount !== null && (
            <Tooltip content={countTooltip(totalCount, totalCapped, patternFiltered)}>
              <span
                className="text-fg-muted font-mono text-[11px] shrink-0"
                data-testid="search-bar-total-count"
              >
                {countLabel(totalCount, totalCapped, patternFiltered)}
              </span>
            </Tooltip>
          )}

          {/* Conditional Prominent Reset Button with Active Filter Count Indicator */}
          {!mobileToolbar && hasActiveFilters && (
            <Button
              variant="warning-soft"
              onClick={handleResetFilters}
              title="Reset all active filters"
              className="ml-auto md:ml-0 shrink-0"
            >
              {/* Named by its text ("Reset 3 active filters") */}
              <RotateCcw className="w-3.5 h-3.5 text-warning-400" aria-hidden="true" />
              <span>Reset</span>
              <span className="bg-warning-500/30 text-warning-200 border border-warning-500/50 text-[10px] font-mono px-1.5 py-0.5 rounded-full font-bold leading-none">
                {' '}
                {activeFilterCount}
                <span className="sr-only"> active filters</span>
              </span>
            </Button>
          )}
          {mobileToolbar && <div className="md:hidden flex-1 min-w-0 flex items-center gap-2">{mobileToolbar}</div>}
        </div>

        {/* Phones with the toolbar: while non-pattern filters are set, a row of their own under it with the count,
            one pill per filter (a tap removes that filter) and Reset, so the chips above never move. When only a
            pattern filter is active, the pattern banner directly below already shows its Clear control. */}
        {mobileToolbar && filterPills.length > 0 && (
          <div
            data-testid="search-bar-filter-row"
            className={`md:hidden -mx-2.5 -mt-2 ${active.query && queryFallbackReason ? '' : '-mb-2.5'} px-3 py-1 bg-surface border-t border-line flex flex-nowrap items-center gap-2`}
          >
            {totalCount !== undefined && totalCount !== null && (
              <Tooltip content={countTooltip(totalCount, totalCapped, patternFiltered)}>
                <span
                  className="text-fg-muted font-mono text-[11px] shrink-0"
                  data-testid="search-bar-total-count"
                >
                  {countLabel(totalCount, totalCapped, patternFiltered)}
                </span>
              </Tooltip>
            )}
            <div className="relative flex-1 min-w-0 overflow-hidden">
              <div className="flex items-center gap-1.5 overflow-x-auto py-0.5 pr-6 scrollbar-none [&::-webkit-scrollbar]:hidden">
                {filterPills.map((pill) => (
                  <FilterPill
                    key={pill.key}
                    variant="removable"
                    mono={pill.mono}
                    data-testid="active-filter-pill"
                    onClick={pill.remove}
                    aria-label={`Remove filter ${pill.label}`}
                    title={`Remove filter ${pill.label}`}
                  >
                    <span className="max-w-32 overflow-x-clip text-ellipsis whitespace-nowrap text-trim">{pill.label}</span>
                    <X className="w-3 h-3 text-accent-400" aria-hidden="true" />
                  </FilterPill>
                ))}
              </div>
              <div className="pointer-events-none absolute right-0 top-0 bottom-0 w-6 bg-linear-to-r from-transparent to-surface" />
            </div>
            <Button
              variant="warning-soft"
              size="xs"
              onClick={handleResetFilters}
              title="Reset all active filters"
              className="h-6.5 shrink-0"
            >
              <RotateCcw className="w-3.5 h-3.5 text-warning-400" aria-hidden="true" />
              <span>Reset</span>
              <span className="sr-only">{` ${activeFilterCount} active filters`}</span>
            </Button>
          </div>
        )}
      </div>

      {active.query && queryFallbackReason && (
        <p
          role="status"
          data-testid="search-fallback-notice"
          className="text-[11px] text-warning-400 leading-snug -mt-1 select-text"
        >
          Searched as plain words: {queryFallbackReason}
        </p>
      )}

      {/* Second Row: Desktop Cohesive Filter Dimension Row (hidden on mobile) */}
      <div className="hidden md:flex flex-wrap items-center gap-2 pt-1.5 border-t border-line-subtle">
        {/* Host / IP Multi-Select */}
        <MultiSelectDropdown
          label="Host / IP"
          options={availableSources}
          selected={activeSources}
          onChange={(newSources) => {
            onFilterChange(withHosts(filters, newSources));
          }}
          placeholder="All Hosts"
          note={facetsTruncated ? facetsNote('hosts', facetsLimit) : undefined}
        />

        {/* App / Container Multi-Select */}
        <MultiSelectDropdown
          label="App / Container"
          options={availableApps}
          selected={activeApps}
          onChange={(newApps) => {
            onFilterChange(withApps(filters, newApps));
          }}
          placeholder="All Apps"
          note={facetsTruncated ? facetsNote('apps', facetsLimit) : undefined}
        />

        {/* Severity Filter Dropdown */}
        <SelectDropdown
          label="Severity"
          options={compactSeverityOptions}
          value={severityValue}
          onChange={handleSeverityChange}
          active={active.severity}
          onClear={handleClearSeverity}
          clearLabel="Clear severity filter"
        />

        {/* Time Preset Selector */}
        <SelectDropdown
          label="Time"
          options={timeOptions('Custom...')}
          value={timePreset}
          onChange={handleTimePresetChange}
          active={active.time}
          onClear={handleClearTime}
          clearLabel="Clear time filter"
        />

        {/* Custom Datetime Pickers */}
        {showCustomTime && (
          // From and To as two boxes of the dropdowns' height, so choosing Custom... does not make the row taller
          <div className="flex items-center gap-2 w-full max-w-full md:w-auto">
            <div className={`flex items-center gap-1 min-w-0 flex-1 h-7.5 bg-surface border ${filters.from ? ACTIVE_BORDER : IDLE_BORDER} rounded-sm px-2.5 focus-within:border-accent-500`}>
              <label htmlFor={`${fieldId}-from`} className="text-fg-muted text-[11px] shrink-0">From:</label>
              <TextField
                id={`${fieldId}-from`}
                type="datetime-local"
                variant="inline"
                mono
                step={1}
                value={toLocalDatetimeInputString(filters.from, timeZone, { includeSeconds: true })}
                onChange={(e) =>
                  onFilterChange({
                    ...filters,
                    from: fromLocalDatetimeInputString(e.target.value, timeZone),
                  })
                }
                className="text-[11px]"
              />
            </div>
            <div className={`flex items-center gap-1 min-w-0 flex-1 h-7.5 bg-surface border ${filters.to ? ACTIVE_BORDER : IDLE_BORDER} rounded-sm px-2.5 focus-within:border-accent-500`}>
              <label htmlFor={`${fieldId}-to`} className="text-fg-muted text-[11px] shrink-0">To:</label>
              <TextField
                id={`${fieldId}-to`}
                type="datetime-local"
                variant="inline"
                mono
                step={1}
                value={toLocalDatetimeInputString(filters.to, timeZone, { includeSeconds: true })}
                onChange={(e) =>
                  onFilterChange({
                    ...filters,
                    to: fromLocalDatetimeInputString(e.target.value, timeZone),
                  })
                }
                className="text-[11px]"
              />
            </div>
            <span title="From and To are times in this zone" className="text-fg-muted text-[11px] font-mono shrink min-w-0 truncate">
              {timeInputZoneLabel(timeZone)}
            </span>
          </div>
        )}

        {exclusionPills.map((pill) => (
          <FilterPill
            key={pill.key}
            variant="removable"
            mono
            data-testid="exclusion-filter-pill"
            onClick={pill.remove}
            aria-label={`Remove filter ${pill.label}`}
            title={`${pill.title}. Click to remove.`}
          >
            <span className="max-w-56 overflow-x-clip text-ellipsis whitespace-nowrap text-trim">{pill.label}</span>
            <X className="w-3 h-3 text-accent-400" aria-hidden="true" />
          </FilterPill>
        ))}

        {viewsError && (
          <span role="alert" className="text-danger-400 text-[11px]">
            {viewsError}
          </span>
        )}

        {/* Desktop Saved Views Dropdown & Logs/Patterns Toggle grouped at the right */}
        <div className="ml-auto flex items-center gap-2 shrink-0">
          <SavedViewsMenu
            variant="desktop"
            views={savedViews}
            isLoading={isViewsLoading}
            activeViewId={activeView?.id ?? null}
            onRenameView={handleRenameView}
            onApplyView={(params) => {
              if (onApplySavedView) onApplySavedView(params);
              else {
                onFilterChange(params);
                onSearch();
              }
            }}
            onTogglePin={handleTogglePin}
            onDeleteView={handleDeleteSavedView}
            onOpenSaveModal={() => setIsSaveModalOpen(true)}
          />

          {!isMobile && viewToggle}
        </div>
      </div>

      {/* Mobile Filter SlideOver Drawer */}
      <SlideOver
        isOpen={isMobileDrawerOpen}
        onClose={() => setIsMobileDrawerOpen(false)}
        title="Filter Logs"
        width="max-w-md"
      >
        <div className="space-y-4 text-xs font-sans">
          {/* Mobile Saved Views Section */}
          {viewsError && (
            <p role="alert" className="text-danger-400 text-[11px]">
              {viewsError}
            </p>
          )}
          <SavedViewsMenu
            variant="mobile"
            views={savedViews}
            isLoading={isViewsLoading}
            activeViewId={activeView?.id ?? null}
            onRenameView={handleRenameView}
            onApplyView={(params) => {
              if (onApplySavedView) onApplySavedView(params);
              else {
                onFilterChange(params);
                onSearch();
              }
              setIsMobileDrawerOpen(false);
            }}
            onTogglePin={handleTogglePin}
            onDeleteView={handleDeleteSavedView}
            onOpenSaveModal={() => setIsSaveModalOpen(true)}
          />

          {/* Host / IP Filter */}
          <div>
            <label className="block text-fg-muted font-medium mb-1.5">Host / IP</label>
            <MultiSelectDropdown
              label="Host / IP"
              options={availableSources}
              selected={activeSources}
              onChange={(newSources) => {
                onFilterChange(withHosts(filters, newSources));
              }}
              placeholder="All Hosts"
              note={facetsTruncated ? facetsNote('hosts', facetsLimit) : undefined}
            />
          </div>

          {/* App / Container Filter */}
          <div>
            <label className="block text-fg-muted font-medium mb-1.5">App / Container</label>
            <MultiSelectDropdown
              label="App / Container"
              options={availableApps}
              selected={activeApps}
              onChange={(newApps) => {
                onFilterChange(withApps(filters, newApps));
              }}
              placeholder="All Apps"
              note={facetsTruncated ? facetsNote('apps', facetsLimit) : undefined}
            />
          </div>

          {/* Severity Filter */}
          <div>
            <label id={`${fieldId}-severity-panel-label`} htmlFor={`${fieldId}-severity-panel`} className="block text-fg-muted font-medium mb-1.5">Severity</label>
            <SelectDropdown
              variant="panel"
              id={`${fieldId}-severity-panel`}
              labelledBy={`${fieldId}-severity-panel-label`}
              label="Severity"
              options={severityOptions}
              value={severityValue}
              onChange={handleSeverityChange}
              active={active.severity}
              onClear={handleClearSeverity}
              clearLabel="Clear severity filter"
            />
          </div>

          {/* Time Preset */}
          <div>
            <label id={`${fieldId}-time-panel-label`} htmlFor={`${fieldId}-time-panel`} className="block text-fg-muted font-medium mb-1.5">Time Range</label>
            <SelectDropdown
              variant="panel"
              id={`${fieldId}-time-panel`}
              labelledBy={`${fieldId}-time-panel-label`}
              label="Time Range"
              options={timeOptions('Custom Range...')}
              value={timePreset}
              onChange={handleTimePresetChange}
              active={active.time}
              onClear={handleClearTime}
              clearLabel="Clear time filter"
            />
          </div>

          {/* Custom Time */}
          {showCustomTime && (
            <div className="w-full space-y-2 p-2.5 bg-canvas rounded-sm border border-line">
              <div>
                <label htmlFor={`${fieldId}-from-panel`} className="block text-fg-muted text-[11px] mb-1">From:</label>
                <div className={`w-full bg-surface border ${filters.from ? ACTIVE_BORDER : IDLE_BORDER} rounded-sm px-2 py-1.5 focus-within:border-accent-500`}>
                  <TextField
                    id={`${fieldId}-from-panel`}
                    type="datetime-local"
                    variant="inline"
                    mono
                    step={1}
                    value={toLocalDatetimeInputString(filters.from, timeZone, { includeSeconds: true })}
                    onChange={(e) =>
                      onFilterChange({
                        ...filters,
                        from: fromLocalDatetimeInputString(e.target.value, timeZone),
                      })
                    }
                    className="text-xs"
                  />
                </div>
              </div>
              <div>
                <label htmlFor={`${fieldId}-to-panel`} className="block text-fg-muted text-[11px] mb-1">To:</label>
                <div className={`w-full bg-surface border ${filters.to ? ACTIVE_BORDER : IDLE_BORDER} rounded-sm px-2 py-1.5 focus-within:border-accent-500`}>
                  <TextField
                    id={`${fieldId}-to-panel`}
                    type="datetime-local"
                    variant="inline"
                    mono
                    step={1}
                    value={toLocalDatetimeInputString(filters.to, timeZone, { includeSeconds: true })}
                    onChange={(e) =>
                      onFilterChange({
                        ...filters,
                        to: fromLocalDatetimeInputString(e.target.value, timeZone),
                      })
                    }
                    className="text-xs"
                  />
                </div>
              </div>
              <p className="text-fg-muted text-[11px]">
                Times in <span className="font-mono">{timeInputZoneLabel(timeZone)}</span>
              </p>
            </div>
          )}

          {/* Actions */}
          <div className="pt-4 border-t border-line-subtle flex items-center gap-2">
            <Button
              variant="primary"
              onClick={() => {
                setIsMobileDrawerOpen(false);
                onSearch();
              }}
              className="flex-1"
            >
              Done
            </Button>
            {hasActiveFilters && (
              <Button
                variant="secondary"
                onClick={() => {
                  handleResetFilters();
                  setIsMobileDrawerOpen(false);
                }}
              >
                Reset
              </Button>
            )}
          </div>
        </div>
      </SlideOver>

      {/* Save View Modal */}
      <SaveViewModal
        isOpen={isSaveModalOpen}
        onClose={() => setIsSaveModalOpen(false)}
        currentFilters={filters}
        onSave={handleSaveViewSubmit}
        existingViews={savedViews}
      />
    </div>
  );
});

LogSearchBar.displayName = 'LogSearchBar';

export default LogSearchBar;


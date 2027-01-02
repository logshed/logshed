import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertCircle, FilterX, Layers, RefreshCw } from 'lucide-react';
import { DropRule, LogFilterParams, PatternListResponse, PatternSummary } from '../../types.ts';
import { fetchPatterns, hasFixedWord, PatternSortField } from '../../api/patterns.ts';
import { fetchDropRules } from '../../api/dropRules.ts';
import { getCachedServerTimezone } from '../../api/settings.ts';
import { formatAgo, formatLocalTimestamp } from '../../utils/formatters.ts';
import { DEFAULT_PATTERN_SORT, PatternSortChoice } from '../../utils/filters.ts';
import { patternListMatches } from '../../utils/patternList.ts';
import { Badge } from '../common/Badge.tsx';
import { SeverityBadge } from '../common/SeverityBadge.tsx';
import { Button, IconButton, RowButton } from '../common/Button.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { Tooltip } from '../common/Tooltip.tsx';
import { HelpTip } from '../common/HelpTip.tsx';
import { TemplateText } from './TemplateText.tsx';
import { ColumnResizeHandle } from './ColumnResizeHandle.tsx';
import { PATTERN_GRID_COLS, PatternResizableColumn, usePatternColumnWidths } from './usePatternColumnWidths.ts';

const SORT_OPTIONS: SelectOption[] = [
  { value: 'count:desc', label: 'Most frequent' },
  { value: 'last_seen:desc', label: 'Last seen' },
  { value: 'first_seen:desc', label: 'Newest first' },
  { value: 'severity:asc', label: 'Most severe' },
];

/** Inline SVG bar sparkline for a pattern's hourly activity across the active filter window. */
const PatternSparkline: React.FC<{ values: number[]; width?: number; height?: number }> = ({
  values,
  width = 88,
  height = 20,
}) => {
  const max = Math.max(1, ...values);
  const n = Math.max(1, values.length);
  const gap = 1;
  const barW = Math.max(1, (width - gap * (n - 1)) / n);
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      aria-hidden="true"
      className="shrink-0 overflow-visible"
    >
      {values.map((v, i) => {
        const barH = v > 0 ? Math.max(2, Math.round((v / max) * height)) : 1;
        const x = i * (barW + gap);
        const y = height - barH;
        return (
          <rect
            key={i}
            x={x}
            y={y}
            width={barW}
            height={barH}
            rx={0.5}
            fill={v > 0 ? 'var(--color-accent-400)' : 'var(--color-raised-strong)'}
          />
        );
      })}
    </svg>
  );
};

/**
 * The drop rule made from this pattern: one that keeps its template, for every app or a list holding
 * its app. Of several, an enabled one, then the first in the rules' order. An old pattern shows its
 * newer pattern's rule first, the one that drops the logs still coming in.
 */
function dropRuleOf(pat: PatternSummary, rules: DropRule[]): DropRule | undefined {
  if (pat.is_overflow) return undefined;
  const ruleFor = (template: string) => {
    const matching = rules.filter((r) => r.pattern_template === template && patternListMatches(r.app_pattern, pat.app_name));
    return matching.find((r) => r.is_enabled) ?? matching[0];
  };
  return (pat.newer_pattern && ruleFor(pat.newer_pattern.template)) ?? ruleFor(pat.template);
}

const DropRuleBadge: React.FC<{ rule: DropRule | undefined }> = ({ rule }) =>
  rule ? <Badge tone={rule.is_enabled ? 'accent' : 'neutral'}>{rule.is_enabled ? 'Drop enabled' : 'Drop disabled'}</Badge> : null;

/**
 * Makes a drop rule from a pattern, or edits the one it has. Its name adds the app and the start of
 * the template. Nothing for a pattern of placeholders and level words only, whose rule would drop unrelated messages.
 */
const DropRuleButton: React.FC<{
  pat: PatternSummary;
  rule: DropRule | undefined;
  onCreate: (pattern: PatternSummary) => void;
  onEdit: (rule: DropRule) => void;
  title?: string;
  className?: string;
}> = ({ pat, rule, onCreate, onEdit, title, className }) => {
  if (!rule && !hasFixedWord((pat.newer_pattern ?? pat).template)) return null;
  const words = rule ? 'Edit rule' : 'Drop rule';
  const start = pat.template.length > 60 ? `${pat.template.slice(0, 60)}...` : pat.template;
  return (
    <Button
      variant="ghost"
      size="sm"
      className={className}
      onClick={(e) => {
        e.stopPropagation();
        if (rule) onEdit(rule);
        else onCreate(pat);
      }}
      title={title}
      aria-label={`${words} for ${pat.app_name || 'no app'}: ${start}`}
    >
      <FilterX className="w-3.5 h-3.5" aria-hidden="true" />
      <span>{words}</span>
    </Button>
  );
};

function formatShare(count: number, totalLogs: number): string {
  if (totalLogs <= 0) return '';
  const pct = (count / totalLogs) * 100;
  if (pct < 0.1) return '<0.1%';
  if (pct >= 0.95) return `${Math.round(pct)}%`;
  return `${pct.toFixed(1)}%`;
}

function formatPatternHost(hosts: string[], hostCount: number): { label: string; title: string } {
  if (!hosts || hosts.length === 0) return { label: '', title: '' };
  const totalHosts = Math.max(hostCount || 0, hosts.length);
  if (totalHosts <= 1) return { label: hosts[0], title: hosts[0] };
  const extra = totalHosts - 1;
  const remaining = totalHosts - hosts.length;
  const title = remaining > 0 ? `${hosts.join(', ')} (+${remaining} more)` : hosts.join(', ');
  return { label: `${hosts[0]} (+${extra})`, title };
}

export interface PatternsViewProps {
  filters: LogFilterParams;
  timeZone?: string;
  sortChoice?: PatternSortChoice;
  onSortChange?: (choice: PatternSortChoice) => void;
  /** Settings > Application > Appearance: mark badges whose logs a severity rule changed. */
  showRewriteMarkers?: boolean;
  onSelectPattern: (pattern: PatternSummary) => void;
  onCreateDropRule: (pattern: PatternSummary) => void;
  /** Called with the rule already made from a pattern, in place of onCreateDropRule. */
  onEditDropRule: (rule: DropRule) => void;
  /** Changes each time a drop rule is saved, so the badges and buttons follow it. */
  dropRulesVersion?: number;
}

const PAGE_SIZE = 100;

export const PatternsView: React.FC<PatternsViewProps> = ({
  filters,
  timeZone,
  sortChoice: controlledSortChoice,
  onSortChange,
  showRewriteMarkers = true,
  onSelectPattern,
  onCreateDropRule,
  onEditDropRule,
  dropRulesVersion = 0,
}) => {
  const [internalSortChoice, setInternalSortChoice] = useState<PatternSortChoice>(DEFAULT_PATTERN_SORT);
  const sortChoice = controlledSortChoice ?? internalSortChoice;
  const setSortChoice = useCallback(
    (next: string) => {
      const choice = next as PatternSortChoice;
      if (onSortChange) onSortChange(choice);
      else setInternalSortChoice(choice);
    },
    [onSortChange],
  );
  const [data, setData] = useState<PatternListResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadTick, setReloadTick] = useState<number>(0);
  const [now, setNow] = useState<number>(() => Date.now());

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, []);

  const [sortField, sortOrder] = useMemo(() => {
    const [f, o] = sortChoice.split(':') as [PatternSortField, 'asc' | 'desc'];
    return [f || 'count', o || 'desc'] as const;
  }, [sortChoice]);

  // Exclude pattern_id when querying the patterns list itself
  const queryKey = useMemo(
    () =>
      JSON.stringify({
        query: filters.query,
        severity_max: filters.severity_max,
        sources: filters.sources,
        source: filters.source,
        apps: filters.apps,
        app_name: filters.app_name,
        exclude_sources: filters.exclude_sources,
        exclude_apps: filters.exclude_apps,
        from: filters.from,
        to: filters.to,
        sortField,
        sortOrder,
        reloadTick,
      }),
    [
      filters.query,
      filters.severity_max,
      filters.sources,
      filters.source,
      filters.apps,
      filters.app_name,
      filters.exclude_sources,
      filters.exclude_apps,
      filters.from,
      filters.to,
      sortField,
      sortOrder,
      reloadTick,
    ],
  );

  const [dropRules, setDropRules] = useState<DropRule[]>([]);
  useEffect(() => {
    let active = true;
    fetchDropRules()
      .then((rules) => active && setDropRules(rules))
      .catch(() => {
        // The patterns still work without them: the rows keep the rules they last had
      });
    return () => {
      active = false;
    };
  }, [reloadTick, dropRulesVersion]);

  // The rule as it is now, not as it was when the view read it: its count has grown since, and saving
  // an old copy would undo a change made elsewhere. A rule deleted meanwhile gives the Drop rule button back.
  const handleEditDropRule = useCallback(
    async (held: DropRule) => {
      let rule: DropRule | undefined = held;
      try {
        const rules = await fetchDropRules();
        setDropRules(rules);
        rule = rules.find((r) => r.id === held.id);
      } catch {
        // Not reachable just now: the copy the view has
      }
      if (rule) onEditDropRule(rule);
    },
    [onEditDropRule],
  );

  // A Load more still running when the filters change would add the old filters' rows
  const loadMoreRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    loadMoreRef.current?.abort();
    loadMoreRef.current = null;
    setLoadingMore(false);
    setLoading(true);
    setError(null);
    fetchPatterns(
      {
        ...filters,
        pattern_id: undefined,
        sort: sortField,
        order: sortOrder,
        limit: PAGE_SIZE,
        offset: 0,
      },
      { signal: controller.signal },
    )
      .then((res) => {
        if (!controller.signal.aborted) {
          setData(res);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : 'Failed to load patterns');
        setLoading(false);
      });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- queryKey captures the exact filter fields that trigger a fetch
  }, [queryKey]);

  const handleLoadMore = useCallback(() => {
    // Not while new filters reload: the shown rows are the old filters', so their count is no offset
    if (!data || loading || loadingMore || data.patterns.length >= data.total) return;
    const controller = new AbortController();
    loadMoreRef.current = controller;
    setLoadingMore(true);
    fetchPatterns(
      {
        ...filters,
        pattern_id: undefined,
        sort: sortField,
        order: sortOrder,
        limit: PAGE_SIZE,
        offset: data.patterns.length,
      },
      { signal: controller.signal },
    )
      .then((more) => {
        if (controller.signal.aborted) return;
        // Counts change while mining runs, so a page by offset can repeat a row of the one before
        setData((prev) => {
          if (!prev) return more;
          const seen = new Set(prev.patterns.map((pat) => pat.id));
          return { ...more, patterns: [...prev.patterns, ...more.patterns.filter((pat) => !seen.has(pat.id))] };
        });
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : 'Failed to load more patterns');
      })
      .finally(() => {
        if (loadMoreRef.current === controller) {
          loadMoreRef.current = null;
          setLoadingMore(false);
        }
      });
  }, [data, loading, loadingMore, filters, sortField, sortOrder]);

  const handleRefresh = useCallback(() => {
    setReloadTick((t) => t + 1);
  }, []);

  const handleRowClick = useCallback(
    (pat: PatternSummary) => (e: React.MouseEvent<HTMLDivElement>) => {
      if ((e.target as HTMLElement).closest('button, a')) return;
      const selection = window.getSelection?.();
      if (selection && !selection.isCollapsed && selection.toString().length > 0) return;
      onSelectPattern(pat);
    },
    [onSelectPattern],
  );

  const tz = timeZone ?? getCachedServerTimezone();
  const patterns = data?.patterns ?? [];
  const totalLogs = data?.total_logs ?? 0;
  const tableRef = useRef<HTMLDivElement | null>(null);
  const columns = usePatternColumnWidths(tableRef);

  const resizableHeading = (
    col: PatternResizableColumn,
    heading: string,
    name: string,
    options?: { side?: 'left' | 'right'; trailingDivider?: boolean },
  ) => {
    const { min, max } = columns.bounds(col);
    const side = options?.side ?? 'right';
    const pad = side === 'left'
      ? (options?.trailingDivider ? 'pl-3 pr-3' : 'pl-3 pr-2')
      : 'pr-3';
    return (
      <div className={`relative self-stretch flex items-center min-w-0 ${pad}`}>
        <span className="overflow-x-clip text-ellipsis whitespace-nowrap text-trim">{heading}</span>
        <ColumnResizeHandle
          label={name}
          width={columns.widths[col]}
          min={min}
          max={max}
          side={side}
          onPreview={(px) => columns.preview(col, px)}
          onCommit={(px) => columns.commit(col, px)}
          onReset={() => columns.reset(col)}
        />
        {options?.trailingDivider && (
          <span aria-hidden="true" className="absolute right-0 top-0 bottom-0 flex w-3 justify-center">
            <span className="w-px bg-line" />
          </span>
        )}
      </div>
    );
  };

  return (
    <div className="flex flex-col flex-1 min-h-0 bg-canvas" data-testid="patterns-view">
      {/* Sub-header with summary and sort */}
      <div className="flex flex-nowrap md:flex-wrap items-center justify-between gap-1.5 md:gap-2 px-3 py-1.5 bg-surface border-b border-line shrink-0">
        <div className="flex items-center gap-1.5 md:gap-2 min-w-0 text-[11px] md:text-xs text-fg-muted">
          <Layers className="hidden md:block w-3.5 h-3.5 text-accent-400 shrink-0" aria-hidden="true" />
          {loading && !data ? (
            <span className="min-w-0 truncate">Loading patterns...</span>
          ) : (
            <span className="min-w-0 truncate">
              <strong className="text-fg font-semibold">{(data?.total ?? 0).toLocaleString()}</strong>{' '}
              {(data?.total ?? 0) === 1 ? 'pattern' : 'patterns'}
              <span className="md:hidden"> · </span>
              <span className="hidden md:inline"> across </span>
              <strong className="text-fg font-semibold">{totalLogs.toLocaleString()}</strong>{' '}
              {totalLogs === 1 ? 'log' : 'logs'}
            </span>
          )}
          <HelpTip topic="pattern counts">
            Counts go by 15-minute blocks, and by whole hours for logs over 2 days old, so a short time range can count a few more logs.
            {' '}Search matches pattern text, where numbers, addresses and other values are hidden.
          </HelpTip>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <SelectDropdown
            variant="toolbar"
            label="Sort"
            value={sortChoice}
            options={SORT_OPTIONS}
            onChange={setSortChoice}
            hideLabelOnMobile
            align="right"
          />
          <span className="hidden md:inline-flex">
            <IconButton
              label="Refresh patterns"
              onClick={handleRefresh}
              disabled={loading}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            </IconButton>
          </span>
        </div>
      </div>

      {/* Body */}
      <div id="console-log-list" tabIndex={-1} className="flex-1 min-h-0 overflow-y-auto focus:outline-none">
        {error ? (
          <div className="flex flex-col items-center justify-center gap-3 p-8 text-center">
            <AlertCircle className="w-6 h-6 text-danger-400" aria-hidden="true" />
            <p className="text-xs text-danger-400">{error}</p>
            <Button variant="secondary" size="sm" onClick={handleRefresh}>
              Retry
            </Button>
          </div>
        ) : loading && patterns.length === 0 ? (
          <div className="flex items-center justify-center gap-2 p-10 text-xs text-fg-muted">
            <RefreshCw className="w-4 h-4 animate-spin text-accent-400" aria-hidden="true" />
            <span>Loading patterns...</span>
          </div>
        ) : patterns.length === 0 ? (
          <div className="flex flex-col items-center justify-center gap-2 p-10 text-center max-w-md mx-auto">
            <Layers className="w-7 h-7 text-fg-subtle" aria-hidden="true" />
            <p className="text-sm font-medium text-fg-soft">No patterns match the current filters</p>
            <p className="text-xs text-fg-muted">
              Patterns are mined in the background from recent logs. Try widening the time range or clearing filters.
            </p>
          </div>
        ) : (
          <>
            {/* Desktop table (lg+ so the 9-column grid always has room for the Pattern track) */}
            <div ref={tableRef} style={columns.styleVars} className="hidden lg:block">
              <div
                ref={columns.headerRef}
                data-testid="patterns-table-header"
                className={`grid ${PATTERN_GRID_COLS} items-center px-3 py-1.5 bg-canvas border-b border-line text-fg-muted text-[11px] font-mono font-semibold uppercase select-none sticky top-0 z-10`}
              >
                <div className="relative self-stretch flex items-center min-w-0 pr-3">
                  <span className="text-trim">SEV</span>
                  <span aria-hidden="true" className="absolute right-0 top-0 bottom-0 flex w-3 justify-center">
                    <span className="w-px bg-line" />
                  </span>
                </div>
                {resizableHeading('host', 'HOST / IP', 'Host')}
                {resizableHeading('app', 'APP / CONTAINER', 'App')}
                <div className="flex min-w-0 items-center pr-3">
                  <span className="text-trim">PATTERN</span>
                </div>
                {resizableHeading('activity', 'ACTIVITY', 'Activity', { side: 'left' })}
                {resizableHeading('count', 'COUNT', 'Count', { side: 'left' })}
                {resizableHeading('firstSeen', 'FIRST SEEN', 'First Seen', { side: 'left' })}
                {resizableHeading('lastSeen', 'LAST SEEN', 'Last Seen', { side: 'left', trailingDivider: true })}
                <div>
                  <span className="text-trim">ACTIONS</span>
                </div>
              </div>
              <div className="divide-y divide-line-subtle">
                {patterns.map((pat) => {
                  const share = formatShare(pat.count, totalLogs);
                  const host = formatPatternHost(pat.hosts, pat.host_count);
                  const rule = dropRuleOf(pat, dropRules);
                  return (
                    <div
                      key={pat.id}
                      data-testid="pattern-row"
                      onClick={handleRowClick(pat)}
                      className={`grid ${PATTERN_GRID_COLS} items-center px-3 py-1 text-[11px] leading-tight hover:bg-surface-hover transition-colors cursor-pointer`}
                    >
                      <div className="flex items-center">
                        <SeverityBadge severity={pat.min_severity} someRewrittenFrom={showRewriteMarkers ? pat.rewritten_from : undefined} />
                      </div>
                      <div className="font-mono text-[11px] text-fg-soft truncate pr-2" title={host.title || '(no host)'}>
                        {host.label || <span className="text-fg-muted italic font-sans">(no host)</span>}
                      </div>
                      <div className="font-mono text-[11px] text-fg-soft truncate pr-2" title={pat.app_name || '(no app)'}>
                        {pat.app_name || <span className="text-fg-muted italic font-sans">(no app)</span>}
                      </div>
                      <div className="min-w-0 pr-3 flex items-center gap-2">
                        <RowButton
                          className="min-w-0"
                          onClick={(e) => {
                            e.stopPropagation();
                            onSelectPattern(pat);
                          }}
                        >
                          <div className="line-clamp-2">
                            <TemplateText template={pat.template} isOverflow={pat.is_overflow} />
                          </div>
                        </RowButton>
                        <DropRuleBadge rule={rule} />
                      </div>
                      <div className="flex items-center pl-3 pr-2">
                        <PatternSparkline values={pat.sparkline} />
                      </div>
                      <div className="text-left font-mono pl-3 pr-2">
                        <div className="text-fg font-semibold">{pat.count.toLocaleString()}</div>
                        {share && <div className="text-[10px] text-fg-muted">{share}</div>}
                      </div>
                      <div className="min-w-0 pl-3 pr-2">
                        <span className="block font-mono text-[11px] text-fg-muted truncate">
                          {formatLocalTimestamp(pat.first_seen, true, tz)}
                        </span>
                      </div>
                      <div className="min-w-0 pl-3 pr-3">
                        <span className="block font-mono text-[11px] text-fg-soft truncate">
                          {formatLocalTimestamp(pat.last_seen, true, tz)}
                        </span>
                      </div>
                      <div className="flex items-center justify-start">
                        {!pat.is_overflow && (
                          <DropRuleButton
                            pat={pat}
                            rule={rule}
                            onCreate={onCreateDropRule}
                            onEdit={handleEditDropRule}
                            title={rule ? 'Edit the drop rule made from this pattern' : 'Create a drop rule from this pattern'}
                          />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Mobile cards */}
            <div className="lg:hidden divide-y divide-line-subtle">
              {patterns.map((pat) => {
                const share = formatShare(pat.count, totalLogs);
                const host = formatPatternHost(pat.hosts, pat.host_count);
                const rule = dropRuleOf(pat, dropRules);
                const fullLastSeen = formatLocalTimestamp(pat.last_seen, true, tz);
                const relativeLastSeen = formatAgo(pat.last_seen, now);
                return (
                  <div
                    key={pat.id}
                    data-testid="pattern-card"
                    onClick={handleRowClick(pat)}
                    className="px-3 py-2 space-y-1 bg-canvas hover:bg-surface-hover transition-colors cursor-pointer"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <SeverityBadge severity={pat.min_severity} someRewrittenFrom={showRewriteMarkers ? pat.rewritten_from : undefined} />
                        <span className="font-mono text-[11px] text-fg-soft truncate" title={host.title ? `${pat.app_name || '(no app)'} (${host.title})` : (pat.app_name || '(no app)')}>
                          {pat.app_name || '(no app)'}
                          {host.label && <span className="text-fg-muted"> ({host.label})</span>}
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <span className="font-mono text-[11px] font-semibold text-fg">
                          {pat.count.toLocaleString()}
                          {share ? <span className="text-[10px] text-fg-muted font-normal ml-1">({share})</span> : null}
                        </span>
                        <PatternSparkline values={pat.sparkline} width={56} height={14} />
                      </div>
                    </div>
                    <RowButton
                      onClick={(e) => {
                        e.stopPropagation();
                        onSelectPattern(pat);
                      }}
                    >
                      <div className="line-clamp-2 text-[11px] leading-tight">
                        <TemplateText template={pat.template} isOverflow={pat.is_overflow} />
                      </div>
                    </RowButton>
                    <div className="flex items-center justify-between gap-2 pt-1 text-[10px] text-fg-muted">
                      <Tooltip content={relativeLastSeen && fullLastSeen ? `Last seen ${fullLastSeen}` : undefined} tapToOpen={false}>
                        <span className="font-mono truncate">
                          {relativeLastSeen ? `Last seen ${relativeLastSeen}` : `Last ${fullLastSeen}`}
                        </span>
                      </Tooltip>
                      {!pat.is_overflow && (
                        <div className="flex items-center gap-1.5 shrink-0">
                          <DropRuleBadge rule={rule} />
                          <DropRuleButton
                            pat={pat}
                            rule={rule}
                            onCreate={onCreateDropRule}
                            onEdit={handleEditDropRule}
                            className="max-md:-my-2 md:-my-1"
                          />
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
            {data && patterns.length < data.total && (
              <div className="flex items-center justify-center py-3 border-t border-line-subtle bg-surface/40">
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={handleLoadMore}
                  disabled={loading || loadingMore}
                >
                  {loadingMore ? (
                    <>
                      <RefreshCw className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                      <span>Loading...</span>
                    </>
                  ) : (
                    <span>
                      Load more ({patterns.length.toLocaleString()} of {data.total.toLocaleString()})
                    </span>
                  )}
                </Button>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
};

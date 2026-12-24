import React, { useEffect, useMemo, useState } from 'react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip as ChartTooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { AlertTriangle, Box, CalendarClock, ChartColumn, Filter, FilterX, HardDrive, Server } from 'lucide-react';
import { fetchStorageInsights } from '../../api/system.ts';
import { InsightSeries, StorageInsights as Insights } from '../../types.ts';
import { formatBytes, formatLocalTimestamp } from '../../utils/formatters.ts';
import { NO_APP_NAME } from '../../utils/filters.ts';
import { SEVERITY_BANDS } from '../../utils/severityBands.ts';
import {
  OTHER_COLOR,
  SERIES_COLORS,
  WEEKDAYS,
  bandCounts,
  byteTicks,
  compactCount,
  consoleDayUrl,
  dayLabel,
  dayTick,
  goToConsole,
  heatShade,
  openInConsole,
  stackedCounts,
} from '../../utils/storageInsights.ts';
import { useServerTimezone } from '../../utils/hooks.ts';
import { Card, CardHeader } from '../common/Card.tsx';
import { DisclosureButton, IconButton } from '../common/Button.tsx';
import { TableColumn, TableHead } from '../common/Table.tsx';
import { DropRuleSpacer, TopSourcesCard } from './TopSourcesCard.tsx';

const CreateDropRuleModal = React.lazy(() =>
  import('../alerts/CreateDropRuleModal.tsx').then((m) => ({ default: m.CreateDropRuleModal }))
);

const TOOLTIP_STYLE: React.CSSProperties = {
  backgroundColor: 'var(--color-surface)',
  borderColor: 'var(--color-line-strong)',
  borderRadius: '8px',
  fontSize: '11px',
};
const AXIS = { stroke: 'var(--color-fg-subtle)', tick: { fontSize: 10 } };
// One width for every chart's counts or sizes, so the charts' left edges line up down the page
const Y_WIDTH = 56;
/** The x axis of days, labelled from the chart's first day. */
const dayAxis = (firstDay: string | number | undefined, edge = false) => ({
  // An area or line starts at the axis's edge, where its first label would not fit beside the counts
  ...(edge ? { padding: { left: 16, right: 8 } } : {}),
  dataKey: 'day',
  height: X_HEIGHT,
  // The first label names the month: where labels crowd, one after it goes instead
  interval: 'preserveStartEnd' as const,
  tickFormatter: (day: string) => dayTick(String(day), firstDay === undefined ? undefined : String(firstDay)),
  ...AXIS,
});
const MARGIN = { top: 8, right: 8, left: 0, bottom: 0 };
const X_HEIGHT = 30;
// The height the bars have in ChartBox (h-56, 224 px), for the smallest part a stacked bar draws
const PLOT_HEIGHT = 224 - MARGIN.top - MARGIN.bottom - X_HEIGHT;
// A few days' bars would otherwise each take a whole slice of the width
const MAX_BAR = 56;
const count = (n: number) => n.toLocaleString();
/** The key a stacked bar's part is drawn from: its count under `key`, raised when too small to see. */
const drawn = (key: string) => `${key}_drawn`;

/** Rows with each key's drawn height beside its count, and the y axis that fits them. */
function stackedRows<T extends Record<string, number | string>>(rows: T[], keys: string[]) {
  const { shown, ticks } = stackedCounts(rows.map((r) => keys.map((k) => Number(r[k]))), PLOT_HEIGHT);
  return {
    rows: rows.map((r, i) => ({ ...r, ...Object.fromEntries(keys.map((k, n) => [drawn(k), shown[i][n]])) })),
    yAxis: { ticks, domain: [0, ticks[ticks.length - 1]] as [number, number], tickFormatter: compactCount, width: Y_WIDTH, ...AXIS },
    // The tooltip shows the count, not the drawn height
    formatter: (_drawn: any, name: any, item: any) => [
      count(Number(item.payload[keys.find((k) => drawn(k) === item.dataKey) ?? ''])),
      name,
    ] as [string, any],
  };
}

/** A chart drawn for sighted users; its figures are in the table under it. */
const ChartBox: React.FC<{ testId: string; children: React.ReactElement }> = ({ testId, children }) => (
  <div
    className="h-56 w-full"
    aria-hidden="true"
    data-testid={testId}
    // Recharts' drawing layers take focus on a press, and the browser drew its focus box round the bars
    onMouseDown={(e) => e.preventDefault()}
  >
    <ResponsiveContainer width="100%" height="100%">
      {children}
    </ResponsiveContainer>
  </div>
);

/** A chart's figures as a table, closed until asked for: the chart's alternative for keyboard and screen reader users. */
const FiguresTable: React.FC<{ caption: string; columns: TableColumn[]; rows: React.ReactNode[][] }> = ({ caption, columns, rows }) => {
  const [open, setOpen] = useState(false);
  return (
    <div className="space-y-2">
      <DisclosureButton open={open} onToggle={() => setOpen((v) => !v)} className="text-[11px] text-fg-muted">
        {open ? 'Hide the figures' : 'Show the figures'}
      </DisclosureButton>
      {open && (
        <div className="overflow-x-auto max-h-80 overflow-y-auto border border-line-subtle rounded-sm" tabIndex={0} aria-label={caption}>
          <table className="w-full text-xs">
            <caption className="sr-only">{caption}</caption>
            <TableHead columns={columns} />
            <tbody>
              {rows.map((cells, i) => (
                <tr key={i} className="border-b border-line-subtle last:border-0">
                  {cells.map((cell, j) =>
                    j === 0 ? (
                      <th key={j} scope="row" className="py-1.5 px-4 text-left font-normal text-fg-soft whitespace-nowrap">
                        {cell}
                      </th>
                    ) : (
                      <td key={j} className={`py-1.5 px-4 whitespace-nowrap ${typeof cell === 'number' ? 'text-right font-mono tabular-nums text-fg' : 'text-fg-soft'}`}>
                        {typeof cell === 'number' ? count(cell) : cell}
                      </td>
                    )
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};

const Legend: React.FC<{ items: { label: string; color: string }[] }> = ({ items }) => (
  <ul className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-fg-muted" aria-hidden="true">
    {items.map((item) => (
      <li key={item.label} className="flex items-center gap-1.5 min-w-0">
        <span className="w-2.5 h-2.5 rounded-xs shrink-0" style={{ backgroundColor: item.color }} />
        <span className="truncate">{item.label}</span>
      </li>
    ))}
  </ul>
);

const right = (label: string): TableColumn => ({ label, align: 'right' });

const LogsPerDayCard: React.FC<{ data: Insights; timeZone?: string }> = ({ data, timeZone }) => {
  const rows = data.days.map((d) => ({ day: d.day, ...bandCounts(d.by_severity), total: d.by_severity.reduce((a, b) => a + b, 0) }));
  const total = rows.reduce((sum, r) => sum + r.total, 0);
  const stack = stackedRows(rows, SEVERITY_BANDS.map((b) => b.key));
  return (
    <Card data-testid="insights-logs-per-day">
      <CardHeader
        icon={<ChartColumn />}
        title="Logs per Day"
        description={`${count(total)} logs over ${rows.length} day${rows.length === 1 ? '' : 's'}`}
        help="Every stored log per day, stacked by severity. Click a day to open it in the Console."
      />
      {data.earlier_logs > 0 && rows.length > 0 && (
        <p className="text-[11px] text-fg-muted mb-2" data-testid="insights-earlier-logs">
          Not shown: {count(data.earlier_logs)} log{data.earlier_logs === 1 ? '' : 's'} dated before {dayLabel(rows[0].day)}, from a
          sender whose clock was wrong.
        </p>
      )}
      <ChartBox testId="insights-logs-chart">
        <BarChart data={stack.rows} margin={MARGIN} maxBarSize={MAX_BAR} accessibilityLayer={false}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--color-line)" vertical={false} />
          <XAxis {...dayAxis(rows[0]?.day)} />
          <YAxis {...stack.yAxis} />
          <ChartTooltip
            cursor={{ fill: 'var(--color-raised)', stroke: 'none' }}
            contentStyle={TOOLTIP_STYLE}
            labelFormatter={(day: any) => `${dayLabel(String(day))} (click to open in the Console)`}
            formatter={stack.formatter}
            isAnimationActive={false}
          />
          {SEVERITY_BANDS.map((band) => (
            <Bar
              key={band.key}
              dataKey={drawn(band.key)}
              name={band.label}
              stackId="logs"
              fill={band.color}
              stroke="var(--color-surface)"
              strokeWidth={1}
              cursor="pointer"
              isAnimationActive={false}
              onClick={(entry: any) => entry?.payload?.day && goToConsole(consoleDayUrl(entry.payload.day, timeZone))}
            />
          ))}
        </BarChart>
      </ChartBox>
      <Legend items={SEVERITY_BANDS.map((b) => ({ label: b.label, color: b.color }))} />
      <FiguresTable
        caption="Logs per day by severity"
        columns={[{ label: 'Day' }, ...SEVERITY_BANDS.map((b) => right(b.label)), right('Total'), { label: 'Console' }]}
        rows={rows.map((r) => {
          const url = consoleDayUrl(r.day, timeZone);
          return [
            dayLabel(r.day),
            ...SEVERITY_BANDS.map((b) => r[b.key]),
            r.total,
            <a key="console" href={url} onClick={(e) => openInConsole(e, url)} className="text-accent-400 hover:text-accent-300 underline">
              Open {dayLabel(r.day)}
            </a>,
          ];
        })}
      />
    </Card>
  );
};

const DiskPerDayCard: React.FC<{ data: Insights }> = ({ data }) => {
  const files = data.day_files;
  const total = files.reduce((sum, f) => sum + f.size_bytes, 0);
  const ticks = byteTicks(Math.max(0, ...files.map((f) => f.size_bytes)));
  return (
    <Card data-testid="insights-disk-per-day">
      <CardHeader
        icon={<HardDrive />}
        title="Disk Use per Day"
        description={`${formatBytes(total)} in ${files.length} day file${files.length === 1 ? '' : 's'}`}
        help="The size of each day file on disk. A day file holds the logs received in one UTC day; today's is still growing. A tall bar is a day that made the database grow."
      />
      <ChartBox testId="insights-disk-chart">
        <BarChart data={files} margin={MARGIN} maxBarSize={MAX_BAR} accessibilityLayer={false}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--color-line)" vertical={false} />
          <XAxis {...dayAxis(files[0]?.day)} />
          <YAxis ticks={ticks} domain={[0, ticks[ticks.length - 1]]} tickFormatter={(v: number) => formatBytes(v)} width={Y_WIDTH} {...AXIS} />
          <ChartTooltip
            cursor={{ fill: 'var(--color-raised)', stroke: 'none' }}
            contentStyle={TOOLTIP_STYLE}
            labelFormatter={(day: any) => `${dayLabel(String(day))} (UTC)`}
            formatter={(value: any) => [formatBytes(Number(value)), 'Size']}
            isAnimationActive={false}
          />
          <Bar dataKey="size_bytes" name="Size" fill="var(--color-accent-600)" isAnimationActive={false} />
        </BarChart>
      </ChartBox>
      <FiguresTable
        caption="Size of each day file"
        columns={[{ label: 'Day (UTC)' }, right('Logs'), right('Size'), { label: 'State' }]}
        rows={files.map((f) => [dayLabel(f.day), f.logs, formatBytes(f.size_bytes), f.state])}
      />
    </Card>
  );
};

function seriesRows(series: InsightSeries) {
  return series.days.map((d) => {
    const row: Record<string, number | string> = { day: d.day, other: d.other };
    d.counts.forEach((c, i) => {
      row[`s${i}`] = c;
    });
    return row;
  });
}

const TopSeriesCard: React.FC<{ kind: 'host' | 'app'; series: InsightSeries }> = ({ kind, series }) => {
  const [dropRule, setDropRule] = useState<string | null>(null);
  const title = kind === 'host' ? 'Top Hosts over Time' : 'Top Apps over Time';
  const rows = seriesRows(series);
  const totals = series.names.map((_, i) => series.days.reduce((sum, d) => sum + d.counts[i], 0));
  const other = series.days.reduce((sum, d) => sum + d.other, 0);
  const filterInConsole = (name: string) => {
    const params = new URLSearchParams();
    params.set(kind === 'host' ? 'source' : 'app', name);
    // No time: the Console's All Time, as the chart counts every stored day
    goToConsole(`/?${params.toString()}`);
  };
  // Other is every host or app but the five named: the Console leaves them out
  const filterOtherInConsole = () => {
    const params = new URLSearchParams();
    params.set(kind === 'host' ? 'not_source' : 'not_app', series.names.join(','));
    goToConsole(`/?${params.toString()}`);
  };
  return (
    <Card data-testid={`insights-top-${kind}s`}>
      <CardHeader
        icon={kind === 'host' ? <Server /> : <Box />}
        title={title}
        help={`The five ${kind}s with the most logs over every stored day, per day.`}
      />
      {series.names.length === 0 ? (
        <p className="text-xs text-fg-muted">No logs stored.</p>
      ) : (
        <>
          <ChartBox testId={`insights-${kind}s-chart`}>
            <AreaChart data={rows} margin={MARGIN} accessibilityLayer={false}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--color-line)" vertical={false} />
              <XAxis {...dayAxis(rows[0]?.day, true)} />
              <YAxis tickFormatter={compactCount} width={Y_WIDTH} {...AXIS} />
              <ChartTooltip
                contentStyle={TOOLTIP_STYLE}
                labelFormatter={(day: any) => dayLabel(String(day))}
                formatter={(value: any, name: any) => [count(Number(value)), name]}
                isAnimationActive={false}
              />
              {series.names.map((name, i) => (
                <Area
                  key={name}
                  dataKey={`s${i}`}
                  name={name}
                  stackId="top"
                  type="monotone"
                  stroke={SERIES_COLORS[i]}
                  fill={SERIES_COLORS[i]}
                  fillOpacity={0.35}
                  isAnimationActive={false}
                />
              ))}
              <Area dataKey="other" name="Other" stackId="top" type="monotone" stroke={OTHER_COLOR} fill={OTHER_COLOR} fillOpacity={0.25} isAnimationActive={false} />
            </AreaChart>
          </ChartBox>
          <ul className="space-y-1" aria-label={`Top ${kind}s`}>
            {series.names.map((name, i) => (
              <li key={name} className="flex items-center justify-between gap-2 text-xs">
                <span className="flex items-center gap-1.5 min-w-0">
                  <span className="w-2.5 h-2.5 rounded-xs shrink-0" style={{ backgroundColor: SERIES_COLORS[i] }} aria-hidden="true" />
                  <span className="truncate text-fg" title={name}>{name}</span>
                </span>
                <span className="flex items-center gap-1 shrink-0">
                  <span className="font-mono text-fg-soft tabular-nums">{count(totals[i])}</span>
                  <IconButton size="sm" onClick={() => filterInConsole(name)} title="Filter in Console" label={`Show the logs of ${name} in the Console`}>
                    <Filter className="w-3.5 h-3.5" />
                  </IconButton>
                  {kind === 'app' && name === NO_APP_NAME ? (
                    // A drop rule names an app: logs without one have none to match
                    <DropRuleSpacer testId="no-app-spacer" />
                  ) : (
                    <IconButton size="sm" onClick={() => setDropRule(name)} title="Create Drop Rule" label={`Create a drop rule for ${name}`}>
                      <FilterX className="w-3.5 h-3.5" />
                    </IconButton>
                  )}
                </span>
              </li>
            ))}
            {other > 0 && (
              <li className="flex items-center justify-between gap-2 text-xs text-fg-muted">
                <span className="flex items-center gap-1.5">
                  <span className="w-2.5 h-2.5 rounded-xs shrink-0" style={{ backgroundColor: OTHER_COLOR }} aria-hidden="true" />
                  <span>Other</span>
                </span>
                <span className="flex items-center gap-1 shrink-0">
                  <span className="font-mono tabular-nums">{count(other)}</span>
                  <IconButton size="sm" onClick={filterOtherInConsole} title="Filter in Console" label={`Show the logs of every other ${kind} in the Console`}>
                    <Filter className="w-3.5 h-3.5" />
                  </IconButton>
                  {/* No drop rule for Other */}
                  <DropRuleSpacer testId="other-spacer" />
                </span>
              </li>
            )}
          </ul>
          <FiguresTable
            caption={`Logs per day of the top ${kind}s`}
            columns={[{ label: 'Day' }, ...series.names.map(right), right('Other')]}
            rows={series.days.map((d) => [dayLabel(d.day), ...d.counts, d.other])}
          />
        </>
      )}
      {dropRule && (
        <React.Suspense fallback={null}>
          <CreateDropRuleModal
            isOpen
            onClose={() => setDropRule(null)}
            initialSource={kind === 'host' ? dropRule : ''}
            initialApp={kind === 'app' ? dropRule : ''}
          />
        </React.Suspense>
      )}
    </Card>
  );
};

const HOUR_LABELS = Array.from({ length: 24 }, (_, h) => String(h).padStart(2, '0'));

const BusyHoursCard: React.FC<{ data: Insights }> = ({ data }) => {
  const grid = data.busy_hours;
  // The cell pointed at or tapped: its count shows in the line under the grid
  const [cell, setCell] = useState<{ d: number; h: number } | null>(null);
  const max = Math.max(0, ...grid.flat());
  let busiest: string | null = null;
  if (max > 0) {
    const flat = grid.flat();
    const at = flat.indexOf(max);
    busiest = `Busiest: ${WEEKDAYS[Math.floor(at / 24)]} ${HOUR_LABELS[at % 24]}:00`;
  }
  return (
    <Card data-testid="insights-busy-hours">
      <CardHeader
        icon={<CalendarClock />}
        title="Busy Hours"
        description={busiest ?? undefined}
        help="Logs per hour of the week over every stored day: the brighter the cell, the more logs."
      />
      <div
        className="overflow-x-auto"
        aria-hidden="true"
        data-testid="insights-heat-map"
        onPointerLeave={(e) => e.pointerType === 'mouse' && setCell(null)}
      >
        <div className="grid gap-px min-w-[320px]" style={{ gridTemplateColumns: '2.25rem repeat(24, minmax(0, 1fr))' }}>
          <span />
          {HOUR_LABELS.map((h, i) => (
            <span key={h} className="text-[10px] text-fg-muted text-center font-mono">{i % 3 === 0 ? h : ''}</span>
          ))}
          {grid.map((row, d) => (
            <React.Fragment key={d}>
              <span className="text-[10px] text-fg-muted pr-1 leading-4">{WEEKDAYS[d].slice(0, 3)}</span>
              {row.map((c, h) => (
                <span
                  key={h}
                  className={`h-4 rounded-xs bg-raised relative overflow-hidden ${cell?.d === d && cell?.h === h ? 'outline outline-1 outline-fg-strong' : ''}`}
                  data-testid={`heat-cell-${d}-${h}`}
                  onPointerEnter={(e) => e.pointerType === 'mouse' && setCell({ d, h })}
                  // pointerdown, not click: iOS Safari sends no click for a first tap that changes the page
                  onPointerDown={() => setCell({ d, h })}
                >
                  <span className="absolute inset-0 bg-accent-500" style={{ opacity: heatShade(c, max) }} />
                </span>
              ))}
            </React.Fragment>
          ))}
        </div>
      </div>
      {/* The table below gives screen readers every count, so this line is for sighted users only */}
      <p className="text-[11px] text-fg-muted mt-2 min-h-4" aria-hidden="true" data-testid="heat-readout">
        {cell
          ? `${WEEKDAYS[cell.d]} ${HOUR_LABELS[cell.h]}:00 to ${HOUR_LABELS[(cell.h + 1) % 24]}:00: ${count(grid[cell.d][cell.h])} log${grid[cell.d][cell.h] === 1 ? '' : 's'}`
          : 'Point at or tap an hour for its count.'}
      </p>
      <FiguresTable
        caption="Logs per hour of the week"
        columns={[{ label: 'Day' }, ...HOUR_LABELS.map((h) => right(`${h}:00`))]}
        rows={grid.map((row, d) => [WEEKDAYS[d], ...row])}
      />
    </Card>
  );
};

const HostProblemsCard: React.FC<{ data: Insights }> = ({ data }) => {
  const problems = data.host_problems;
  const rows = problems.days.map((d) => {
    const row: Record<string, number | string> = { day: d.day };
    problems.names.forEach((_, i) => {
      row[`s${i}`] = d.errors[i] + d.warnings[i];
    });
    return row;
  });
  return (
    <Card data-testid="insights-host-problems">
      <CardHeader
        icon={<AlertTriangle />}
        title="Errors and Warnings per Host"
        help="Warnings and errors (and worse) per day for the five hosts with the most of them."
      />
      {problems.names.length === 0 ? (
        <p className="text-xs text-fg-muted">No errors or warnings stored.</p>
      ) : (
        <>
          <ChartBox testId="insights-problems-chart">
            <LineChart data={rows} margin={MARGIN} accessibilityLayer={false}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--color-line)" vertical={false} />
              <XAxis {...dayAxis(rows[0]?.day, true)} />
              <YAxis tickFormatter={compactCount} width={Y_WIDTH} {...AXIS} />
              <ChartTooltip
                contentStyle={TOOLTIP_STYLE}
                labelFormatter={(day: any) => dayLabel(String(day))}
                formatter={(value: any, name: any) => [count(Number(value)), name]}
                isAnimationActive={false}
              />
              {problems.names.map((name, i) => (
                <Line key={name} dataKey={`s${i}`} name={name} stroke={SERIES_COLORS[i]} strokeWidth={2} dot={false} isAnimationActive={false} />
              ))}
            </LineChart>
          </ChartBox>
          <Legend items={problems.names.map((n, i) => ({ label: n, color: SERIES_COLORS[i] }))} />
          <FiguresTable
            caption="Errors and warnings per host per day"
            columns={[{ label: 'Day' }, ...problems.names.map((n) => right(`${n} (errors / warnings)`))]}
            rows={problems.days.map((d) => [
              dayLabel(d.day),
              ...problems.names.map((_, i) => `${count(d.errors[i])} / ${count(d.warnings[i])}`),
            ])}
          />
        </>
      )}
    </Card>
  );
};

const DropsCard: React.FC<{ data: Insights }> = ({ data }) => {
  const drops = data.drops;
  const names = drops.rules.map((r) => r.name);
  const rows = seriesRows({ names, days: drops.days });
  const total = drops.days.reduce((sum, d) => sum + d.other + d.counts.reduce((a, b) => a + b, 0), 0);
  const hasOther = drops.days.some((d) => d.other > 0);
  const stack = stackedRows(rows, [...names.map((_, i) => `s${i}`), 'other']);
  return (
    <Card data-testid="insights-drops">
      <CardHeader
        icon={<FilterX />}
        title="What Drop Rules Saved"
        description={total > 0 ? `${count(total)} logs dropped` : undefined}
        help="Logs each drop rule dropped per UTC day (the five that dropped most, and the rest), counted since LogShed 2.0.0 and kept for the retention period. Dropped logs take no space."
      />
      {names.length === 0 ? (
        <p className="text-xs text-fg-muted">
          No drops counted per day yet. Counting started with LogShed 2.0.0; each rule&apos;s all-time count is under Operations, Drop
          Rules.
        </p>
      ) : (
        <>
          <ChartBox testId="insights-drops-chart">
            <BarChart data={stack.rows} margin={MARGIN} maxBarSize={MAX_BAR} accessibilityLayer={false}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--color-line)" vertical={false} />
              <XAxis {...dayAxis(rows[0]?.day)} />
              <YAxis {...stack.yAxis} />
              <ChartTooltip
                cursor={{ fill: 'var(--color-raised)', stroke: 'none' }}
                contentStyle={TOOLTIP_STYLE}
                labelFormatter={(day: any) => `${dayLabel(String(day))} (UTC)`}
                formatter={stack.formatter}
                isAnimationActive={false}
              />
              {names.map((name, i) => (
                <Bar key={drops.rules[i].id} dataKey={drawn(`s${i}`)} name={name} stackId="drops" fill={SERIES_COLORS[i]} stroke="var(--color-surface)" strokeWidth={1} isAnimationActive={false} />
              ))}
              {hasOther && (
                <Bar dataKey={drawn('other')} name="Other rules" stackId="drops" fill={OTHER_COLOR} stroke="var(--color-surface)" strokeWidth={1} isAnimationActive={false} />
              )}
            </BarChart>
          </ChartBox>
          <Legend
            items={[
              ...names.map((n, i) => ({ label: n, color: SERIES_COLORS[i] })),
              ...(hasOther ? [{ label: 'Other rules', color: OTHER_COLOR }] : []),
            ]}
          />
          <FiguresTable
            caption="Logs dropped per drop rule per UTC day"
            columns={[{ label: 'Day (UTC)' }, ...names.map(right), ...(hasOther ? [right('Other rules')] : [])]}
            rows={drops.days.map((d) => [dayLabel(d.day), ...d.counts, ...(hasOther ? [d.other] : [])])}
          />
        </>
      )}
    </Card>
  );
};

/** The Storage page's Insights tab: what the stored logs are, day by day, over the retention period. */
export const StorageInsights: React.FC = () => {
  const serverTimezone = useServerTimezone();
  const [data, setData] = useState<Insights | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetchStorageInsights()
      .then((res) => active && setData(res))
      .catch((err: unknown) => active && setFailed(err instanceof Error ? err.message : 'The insights could not be loaded.'));
    return () => {
      active = false;
    };
  }, []);

  const timeZone = data?.timezone ?? serverTimezone;
  const asOf = useMemo(() => (data ? formatLocalTimestamp(data.as_of, false, timeZone).slice(-5) : null), [data, timeZone]);

  return (
    <div className="space-y-4">
      {/* The last 24 hours, kept up to date: the cards under it are per day over every stored day */}
      <TopSourcesCard />
      <PerDayInsights data={data} failed={failed} timeZone={timeZone} asOf={asOf} />
    </div>
  );
};

const PerDayInsights: React.FC<{ data: Insights | null; failed: string | null; timeZone?: string; asOf: string | null }> = ({
  data,
  failed,
  timeZone,
  asOf,
}) => {
  if (failed && !data) {
    return <p className="text-xs text-danger-400" role="alert">The insights could not be loaded: {failed}</p>;
  }
  if (!data) {
    return <p className="text-xs text-fg-muted" role="status">Working out the insights...</p>;
  }
  if (data.days.length === 0) {
    return (
      <Card>
        <CardHeader icon={<ChartColumn />} title="Insights" />
        <p className="text-xs text-fg-muted">No logs stored yet. The charts fill in as logs arrive.</p>
      </Card>
    );
  }
  return (
    <div className="space-y-4" data-testid="storage-insights">
      <p className="text-[11px] text-fg-muted">
        Figures below as of {asOf}
        {timeZone ? ` (${timeZone})` : ''}, with each log under its own time on the server&apos;s clock. They are counted again when this tab is opened more than 5 minutes later.
      </p>
      <LogsPerDayCard data={data} timeZone={timeZone} />
      <DiskPerDayCard data={data} />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <TopSeriesCard kind="host" series={data.hosts} />
        <TopSeriesCard kind="app" series={data.apps} />
      </div>
      <BusyHoursCard data={data} />
      <HostProblemsCard data={data} />
      <DropsCard data={data} />
    </div>
  );
};

export default StorageInsights;

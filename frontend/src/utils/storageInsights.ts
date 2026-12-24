import { MONTH_NAMES, fromLocalDatetimeInputString } from './formatters.ts';
import { SEVERITY_BANDS, SeverityBandKey } from './severityBands.ts';
import { raiseSmallParts } from './stackedBars.ts';

/** The colours of a top-five series (most first) and of the rest, from the colour roles. */
export const SERIES_COLORS = [
  'var(--color-accent-500)',
  'var(--color-highlight-400)',
  'var(--color-warning-400)',
  'var(--color-success-400)',
  'var(--color-marker-400)',
] as const;
export const OTHER_COLOR = 'var(--color-neutral-600)';

export const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'] as const;

/** '2026-03-27' as '27 Mar'. */
export function dayLabel(day: string): string {
  const [, month, date] = day.split('-').map(Number);
  if (!month || !date) return day;
  return `${date} ${MONTH_NAMES[month - 1]}`;
}

/**
 * A day's axis label: the date alone, with the month on the chart's first day, so a phone's narrow
 * chart has room to label every day of a fortnight. A 1st gets its month too, unless it is one or
 * two days after the first day, where its long label would crowd the first one off the axis.
 */
export function dayTick(day: string, firstDay: string | undefined): string {
  const [, month, date] = day.split('-').map(Number);
  if (!month || !date) return day;
  if (day === firstDay) return dayLabel(day);
  if (date !== 1 || !firstDay) return String(date);
  const nearStart = [nextDay(firstDay), nextDay(nextDay(firstDay))].includes(day);
  return nearStart ? String(date) : dayLabel(day);
}

/** The day after a 'YYYY-MM-DD' day. */
export function nextDay(day: string): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/** The Console showing one day of the server's time zone, from its midnight to the next. */
export function consoleDayUrl(day: string, timeZone?: string): string {
  const params = new URLSearchParams();
  params.set('time', fromLocalDatetimeInputString(`${day}T00:00`, timeZone) ?? `${day}T00:00:00Z`);
  params.set('to', fromLocalDatetimeInputString(`${nextDay(day)}T00:00`, timeZone) ?? `${nextDay(day)}T00:00:00Z`);
  return `/?${params.toString()}`;
}

/** A plain click switches to the Console in place; a modified click (new tab or window) is left to the browser. */
export function openInConsole(e: { metaKey: boolean; ctrlKey: boolean; shiftKey: boolean; altKey: boolean; button: number; preventDefault: () => void }, url: string): void {
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
  e.preventDefault();
  goToConsole(url);
}

export function goToConsole(url: string): void {
  window.history.pushState(null, '', url);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

/** A day's 8 severity counts added up into the chart's four bands. */
export function bandCounts(bySeverity: number[]): Record<SeverityBandKey, number> {
  const out = {} as Record<SeverityBandKey, number>;
  for (const band of SEVERITY_BANDS) {
    out[band.key] = band.levels.reduce<number>((sum, level) => sum + (bySeverity[level] ?? 0), 0);
  }
  return out;
}

/** How strongly a busy-hours cell is shaded: 0 for none, then 0.15 to 1 by its share of the busiest hour. */
export function heatShade(count: number, max: number): number {
  if (count <= 0 || max <= 0) return 0;
  return 0.15 + 0.85 * (count / max);
}

/** A count in a few characters: 950, 12.3k, 4.5M. */
export function compactCount(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
  return `${(n / 1_000_000).toFixed(n < 10_000_000 ? 1 : 0)}M`;
}

/** Y axis ticks for a chart of counts, up to max or just above it, at steps of 1, 2, 2.5 or 5 x a power of ten (whole numbers only). */
export function countTicks(max: number): number[] {
  if (!Number.isFinite(max) || max <= 0) return [0, 1];
  const rough = Math.max(1, max / 4);
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= rough && Number.isInteger(s)) ?? 10 * power;
  const ticks = [0];
  while (ticks[ticks.length - 1] < max) ticks.push(ticks.length * step);
  return ticks;
}

/**
 * A stacked chart of counts with its small parts raised to a visible height: what each part is drawn
 * as, and the axis's ticks, whose last one is the axis's top. Raising can make a bar taller than its
 * total, so the axis grows until every raised bar fits.
 */
export function stackedCounts(bars: number[][], plotHeightPx: number): { shown: number[][]; ticks: number[] } {
  const tallest = (all: number[][]) => Math.max(0, ...all.map((parts) => parts.reduce((a, v) => a + v, 0)));
  let ticks = countTicks(tallest(bars));
  for (;;) {
    const top = ticks[ticks.length - 1];
    const shown = raiseSmallParts(bars, top, plotHeightPx);
    if (tallest(shown) <= top) return { shown, ticks };
    ticks = countTicks(tallest(shown));
  }
}

/** Y axis ticks for a byte chart at round binary steps (1, 2, 2.5 or 5 x a power of ten, in the
 * unit `formatBytes` shows), so the axis reads 2 MB, 4 MB ... and not 2.38 MB, 4.77 MB. */
export function byteTicks(max: number, target = 4): number[] {
  if (!Number.isFinite(max) || max <= 0) return [0];
  const unit = 1024 ** Math.min(5, Math.max(0, Math.floor(Math.log(max) / Math.log(1024))));
  const rough = max / unit / target;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 2.5, 5, 10].find((m) => m * power >= rough) ?? 10) * power * unit;
  const ticks: number[] = [];
  for (let v = 0; v < max + step; v += step) ticks.push(v);
  return ticks;
}

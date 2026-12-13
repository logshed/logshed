import { formatBytes } from './formatters.ts';

/** The day files' sizes the estimate reads (the Storage overview's log_files). */
export interface DayFileSize {
  day: string;
  state: string;
  size_bytes: number | null;
}

/** How many of the newest sealed day files the rate is taken from. */
export const ESTIMATE_DAYS = 7;

export interface RetentionEstimate {
  /** "30 days: about 1.2 GB at the last 7 days' rate", or the reason there is none yet. */
  text: string;
  /** "At that rate the disk is full in about 12 days.", when it would fill within the retention period. */
  diskFull: string | null;
}

/**
 * The disk the chosen retention needs at the rate of the newest sealed day files (today's file is
 * still growing, so it is left out), and when the disk would be full on the way there: the day
 * files grow by a day's worth each day until they hold `days` days.
 */
export function retentionEstimate(
  days: number,
  files: DayFileSize[] | undefined,
  diskFreeBytes: number | undefined
): RetentionEstimate {
  const sealed = (files ?? [])
    .filter((f): f is DayFileSize & { size_bytes: number } => f.state === 'sealed' && (f.size_bytes ?? 0) > 0)
    .sort((a, b) => (a.day < b.day ? 1 : -1))
    .slice(0, ESTIMATE_DAYS);
  if (sealed.length === 0) {
    return { text: 'An estimate of the disk needed shows once a full day of logs is stored.', diskFull: null };
  }
  const perDay = sealed.reduce((sum, f) => sum + f.size_bytes, 0) / sealed.length;
  // The daily cleanup deletes only whole day files older than the period, so just before it runs
  // there is one file more than the days kept (the oldest, partly inside the period)
  const needed = perDay * (days + 1);
  const rate = sealed.length === 1 ? "the last day's rate" : `the last ${sealed.length} days' rate`;
  const text = `${days} day${days === 1 ? '' : 's'}: about ${roughBytes(needed)} at ${rate}.`;

  let diskFull: string | null = null;
  if (diskFreeBytes !== undefined && diskFreeBytes >= 0) {
    const stored = (files ?? []).reduce((sum, f) => sum + Math.max(0, f.size_bytes ?? 0), 0);
    if (needed - stored > diskFreeBytes) {
      const fullIn = Math.max(1, Math.floor(diskFreeBytes / perDay));
      diskFull = `At that rate the disk is full in about ${fullIn} day${fullIn === 1 ? '' : 's'}.`;
    }
  }
  return { text, diskFull };
}

/** An estimate's size without false precision: one decimal under 10 of its unit, else whole units
 * ("about 1.2 GB", "about 102 MB", not "about 101.53 MB"). */
function roughBytes(bytes: number): string {
  const [value, unit] = formatBytes(bytes).split(' ');
  const n = Number(value);
  return `${n < 10 ? Math.round(n * 10) / 10 : Math.round(n)} ${unit}`;
}

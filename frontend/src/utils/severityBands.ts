/**
 * The four severity bands the volume charts stack (the Console's histogram, the Storage insights),
 * worst first, each with its colour role and the syslog severities it holds.
 */
export const SEVERITY_BANDS = [
  { key: 'error', label: 'Error and worse', color: 'var(--color-danger-500)', swatch: 'bg-danger-500', levels: [0, 1, 2, 3] },
  { key: 'warning', label: 'Warning', color: 'var(--color-warning-500)', swatch: 'bg-warning-500', levels: [4] },
  { key: 'info', label: 'Notice and info', color: 'var(--color-accent-600)', swatch: 'bg-accent-600', levels: [5, 6] },
  { key: 'debug', label: 'Debug', color: 'var(--color-neutral-500)', swatch: 'bg-neutral-500', levels: [7] },
] as const;

export type SeverityBandKey = (typeof SEVERITY_BANDS)[number]['key'];

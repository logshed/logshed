/**
 * Case-insensitive alphabetical comparator with a deterministic exact-order tie-breaker
 * for names that differ only in case.
 */
export function compareNames(a: string, b: string): number {
  const ci = a.localeCompare(b, undefined, { sensitivity: 'base' });
  if (ci !== 0) return ci;
  return a < b ? -1 : a > b ? 1 : 0;
}

/** Returns a new array of strings sorted case-insensitively alphabetically. */
export function sortNames(values: Iterable<string>): string[] {
  return Array.from(values).sort(compareNames);
}

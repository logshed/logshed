// @vitest-environment node
import fs from 'node:fs';
import path from 'node:path';
import { describe, it, expect } from 'vitest';
import type { LogEntry } from '../types.ts';
import { matchesSearchQuery } from '../utils/searchQuery.ts';

// The search cases backend/tests/test_search_filter_cases.py runs against history search: the
// Console's live view must show the logs a reload would find. (Its host, app and severity filters
// run in the backend's live stream, so the filter cases are tested there only.)
interface SearchCase {
  query: string;
  matches: string[];
  console_matches?: string[];
  why?: string;
}

const cases = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, '../../../backend/tests/fixtures/search_filter_cases.json'), 'utf8'),
) as { logs: Record<string, Partial<LogEntry>>; searches: SearchCase[] };

const logs = Object.entries(cases.logs).map(([name, fields], i) => ({
  name,
  log: { id: i + 1, timestamp: '', received_at: '', facility: 1, raw: fields.message, ...fields } as LogEntry,
}));

describe('search cases shared with history search', () => {
  it('has cases to run', () => {
    expect(cases.searches.length).toBeGreaterThan(20);
  });

  it.each(cases.searches.map((c) => [c.query, c] as const))('%s', (_query, c) => {
    const found = logs.filter(({ log }) => matchesSearchQuery(log, c.query)).map(({ name }) => name);
    expect(found.sort()).toEqual([...(c.console_matches ?? c.matches)].sort());
  });
});

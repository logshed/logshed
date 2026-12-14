import { describe, it, expect, beforeEach } from 'vitest';
import {
  DEFAULT_PATTERN_SORT,
  parseFiltersFromUrl,
  parsePatternNewOnlyFromUrl,
  parsePatternSortFromUrl,
  syncFiltersToUrl,
} from '../utils/filters.ts';

describe('URL Filter Deep-Linking and Synchronization', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('parses q, app, source, severity, and time from URL parameters', () => {
    window.history.replaceState(
      null,
      '',
      '/?q=connection+refused&severity=3&app=traefik,nginx&source=192.168.1.1,router&time=2026-09-01T00:00:00Z'
    );

    const filters = parseFiltersFromUrl();
    expect(filters.query).toBe('connection refused');
    expect(filters.severity_max).toBe(3);
    expect(filters.apps).toEqual(['traefik', 'nginx']);
    expect(filters.sources).toEqual(['192.168.1.1', 'router']);
    expect(filters.from).toBe('2026-09-01T00:00:00Z');
  });

  it('parses a single app and a single source into one-item lists', () => {
    window.history.replaceState(null, '', '/?app=traefik&source=router');

    const filters = parseFiltersFromUrl();
    expect(filters).toEqual({ apps: ['traefik'], sources: ['router'] });
  });

  it('handles empty or malformed URL search strings gracefully', () => {
    window.history.replaceState(null, '', '/?severity=invalid&q=');

    const filters = parseFiltersFromUrl();
    expect(filters.query).toBeUndefined();
    expect(filters.severity_max).toBeUndefined();
  });

  it('synchronizes filters to browser history URL search params', () => {
    syncFiltersToUrl({
      query: 'panic',
      severity_max: 2,
      apps: ['postgres'],
      sources: ['db-01'],
      from: '2026-09-18T00:00:00Z',
    });

    const params = new URLSearchParams(window.location.search);
    expect(params.get('q')).toBe('panic');
    expect(params.get('severity')).toBe('2');
    expect(params.get('app')).toBe('postgres');
    expect(params.get('source')).toBe('db-01');
    expect(params.get('time')).toBe('2026-09-18T00:00:00Z');

    // Removing filters clears them from the URL
    syncFiltersToUrl({});
    expect(window.location.search).toBe('');
  });
});

describe('URL end time (to) for absolute Console ranges', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('reads to into filters.to alongside time', () => {
    window.history.replaceState(null, '', '/?time=2026-10-13T10%3A00%3A00.000Z&to=2026-10-13T12%3A00%3A00.000Z');
    const filters = parseFiltersFromUrl();
    expect(filters.from).toBe('2026-10-13T10:00:00.000Z');
    expect(filters.to).toBe('2026-10-13T12:00:00.000Z');
  });

  it('leaves filters.to unset when the URL has no to', () => {
    window.history.replaceState(null, '', '/?time=1h');
    expect(parseFiltersFromUrl().to).toBeUndefined();
    window.history.replaceState(null, '', '/?to=');
    expect(parseFiltersFromUrl().to).toBeUndefined();
  });

  it('writes to in the same format as time', () => {
    syncFiltersToUrl({ from: '2026-10-13T10:00:00.000Z', to: '2026-10-13T12:00:00.000Z' });
    const params = new URLSearchParams(window.location.search);
    expect(params.get('time')).toBe('2026-10-13T10:00:00.000Z');
    expect(params.get('to')).toBe('2026-10-13T12:00:00.000Z');
  });

  it('clears to when the end time is removed, keeping the other params', () => {
    window.history.replaceState(null, '', '/?q=disk&time=2026-10-13T10%3A00%3A00.000Z&to=2026-10-13T12%3A00%3A00.000Z');
    syncFiltersToUrl({ query: 'disk', from: '2026-10-13T10:00:00.000Z' });
    const params = new URLSearchParams(window.location.search);
    expect(params.has('to')).toBe(false);
    expect(params.get('time')).toBe('2026-10-13T10:00:00.000Z');
    expect(params.get('q')).toBe('disk');

    syncFiltersToUrl({});
    expect(window.location.search).toBe('');
  });

  it('round-trips a URL with time and to', () => {
    window.history.replaceState(null, '', '/?time=2026-10-13T10%3A00%3A00.000Z&to=2026-10-13T12%3A00%3A00.000Z');
    const before = window.location.search;
    syncFiltersToUrl(parseFiltersFromUrl());
    expect(new URLSearchParams(window.location.search).toString()).toBe(new URLSearchParams(before).toString());
  });
});

describe('URL Patterns sort synchronization (psort)', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('parses valid psort values and falls back to count:desc for missing or invalid values', () => {
    expect(parsePatternSortFromUrl()).toBe(DEFAULT_PATTERN_SORT);
    window.history.replaceState(null, '', '/?view=patterns&psort=last_seen%3Adesc');
    expect(parsePatternSortFromUrl()).toBe('last_seen:desc');
    window.history.replaceState(null, '', '/?view=patterns&psort=bogus');
    expect(parsePatternSortFromUrl()).toBe(DEFAULT_PATTERN_SORT);
  });

  it('writes psort only for non-default sorts in patterns view and clears it in logs view', () => {
    syncFiltersToUrl({}, 'patterns', 'count:desc');
    expect(window.location.search).toBe('?view=patterns');

    syncFiltersToUrl({}, 'patterns', 'severity:asc');
    expect(new URLSearchParams(window.location.search).get('psort')).toBe('severity:asc');

    syncFiltersToUrl({}, 'logs', 'severity:asc');
    expect(window.location.search).toBe('');
  });
});

describe('URL Patterns New toggle (pnew)', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('reads pnew=1 as on and anything else as off', () => {
    expect(parsePatternNewOnlyFromUrl()).toBe(false);
    window.history.replaceState(null, '', '/?view=patterns&pnew=1');
    expect(parsePatternNewOnlyFromUrl()).toBe(true);
    window.history.replaceState(null, '', '/?view=patterns&pnew=yes');
    expect(parsePatternNewOnlyFromUrl()).toBe(false);
  });

  it('writes pnew only while on in patterns view and clears it in logs view', () => {
    syncFiltersToUrl({}, 'patterns', 'count:desc', false);
    expect(window.location.search).toBe('?view=patterns');
    syncFiltersToUrl({}, 'patterns', 'count:desc', true);
    expect(window.location.search).toBe('?view=patterns&pnew=1');
    syncFiltersToUrl({}, 'logs', 'count:desc', true);
    expect(window.location.search).toBe('');
  });
});

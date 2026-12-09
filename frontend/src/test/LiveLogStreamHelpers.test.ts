// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { matchesSearchQuery, compileSearchQuery } from '../utils/searchQuery.ts';
import { rankQuickFilterChips, countQuickFilterVolumes } from '../utils/quickFilters.ts';
import {
  appFilterList,
  hasActiveLogFilters,
  hostFilterList,
  renameFilterHosts,
  toggleListValue,
  withApps,
  withHostAppLists,
  withHosts,
} from '../utils/filters.ts';
import { isDockerRow, mergeRowsInTimeOrder, prepareLogEntry } from '../utils/logEntry.ts';
import { diffSources } from '../components/logs/useSourcesConfig.ts';
import { DockerEndpoint, LogEntry } from '../types.ts';

const sampleLog: LogEntry = {
  id: 101,
  timestamp: '2026-09-03T14:30:15.123Z',
  received_at: '2026-09-03T14:30:15.150Z',
  source_ip: '192.168.1.50',
  source_alias: 'homelab-host',
  app_name: 'nginx',
  facility: 1,
  severity: 3,
  message: 'Nginx upstream connection timeout',
  raw: '<11>1 2026-09-03T14:30:15.123Z homelab-host nginx - - - Nginx upstream connection timeout',
};

describe('prepareLogEntry row message', () => {
  it('shows a JSON line by its msg and keeps the stored message whole', () => {
    const message = '{"level":"info","ts":"2026-09-03T14:30:15Z","msg":"handled request","status":200}';
    const row = prepareLogEntry({ ...sampleLog, message });
    expect(row.cleanedMessage).toBe('handled request');
    expect(row.message).toBe(message);
  });

  it('tidies a line that is not JSON as before', () => {
    const row = prepareLogEntry({ ...sampleLog, message: '[INFO] [celery.worker.strategy] Task received' });
    expect(row.cleanedMessage).toBe('[celery.worker.strategy] Task received');
  });
});

describe('matchesSearchQuery Helper Function', () => {
  const baseLog: LogEntry = {
    id: 999,
    timestamp: '2026-09-03T12:00:00.000Z',
    received_at: '2026-09-03T12:00:00.010Z',
    source_ip: '192.168.1.50',
    source_alias: 'homelab-host',
    app_name: 'nginx',
    facility: 1,
    severity: 3,
    message: 'Upstream connection timeout to microservice',
    raw: 'raw log',
  };

  it('matches all logs when query is empty or whitespace', () => {
    expect(matchesSearchQuery(baseLog, '')).toBe(true);
    expect(matchesSearchQuery(baseLog, '   ')).toBe(true);
    expect(matchesSearchQuery(baseLog, undefined)).toBe(true);
  });

  it('matches the message, app and host name in any case, but not the address of a host with a name', () => {
    expect(matchesSearchQuery(baseLog, 'timeout')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'TIMEOUT')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'NGINX')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'homelab')).toBe(true);
    // History search does not index the address, so a reload would not find the row either
    expect(matchesSearchQuery(baseLog, '192.168.1.50')).toBe(false);
    expect(matchesSearchQuery(baseLog, 'host:192.168.1.50')).toBe(false);
    expect(matchesSearchQuery({ ...baseLog, source_alias: '192.168.1.50' }, 'host:192.168.1.50')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'unrelated-keyword')).toBe(false);
  });

  it('matches multiple space-separated terms', () => {
    expect(matchesSearchQuery(baseLog, 'nginx timeout')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'homelab microservice')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'nginx missing_term')).toBe(false);
  });

  it('supports precompiled regex patterns when explicitly supplied', () => {
    expect(matchesSearchQuery(baseLog, '^Upstream.*timeout', /^Upstream.*timeout/i)).toBe(true);
    expect(matchesSearchQuery(baseLog, 'microservice$', /microservice$/i)).toBe(true);
    expect(matchesSearchQuery(baseLog, '^microservice', /^microservice/i)).toBe(false);
  });

  it('does not dynamically compile arbitrary regex queries to prevent ReDoS', () => {
    expect(matchesSearchQuery(baseLog, '^Upstream.*timeout')).toBe(false);
  });

  it('supports column-specific queries like app_name: and source:', () => {
    expect(matchesSearchQuery(baseLog, 'app_name:nginx')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'app:nginx')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'app_name:postgres')).toBe(false);
    expect(matchesSearchQuery(baseLog, 'source:homelab-host')).toBe(true);
    expect(matchesSearchQuery(baseLog, 'source:router')).toBe(false);
    expect(matchesSearchQuery(baseLog, 'message:timeout')).toBe(true);
  });

  it('matches terms of one or two letters as whole words, as history search does', () => {
    const shortLog = { ...baseLog, message: 'disk io error on sd b', app_name: 'kernel' };
    expect(matchesSearchQuery(shortLog, 'io')).toBe(true);
    expect(matchesSearchQuery(shortLog, 'er')).toBe(false);
    expect(matchesSearchQuery(shortLog, 'er*')).toBe(true);
    expect(matchesSearchQuery(shortLog, 'err')).toBe(true);
    expect(matchesSearchQuery(shortLog, 'app:ke')).toBe(false);
    expect(matchesSearchQuery(shortLog, 'app:ker')).toBe(true);
  });
});

describe('matchesSearchQuery AND, OR and NOT like history search', () => {
  const MESSAGES = ['alpha', 'bravo', 'charlie', 'alpha charlie', 'bravo charlie', 'alpha bravo', 'alpha bravo charlie'];
  const makeLog = (message: string, extra: Partial<LogEntry> = {}): LogEntry => ({
    id: 1,
    timestamp: '2026-10-20T10:00:00.000Z',
    received_at: '2026-10-20T10:00:00.010Z',
    source_ip: '10.0.0.9',
    source_alias: 'h1',
    app_name: 'svc',
    facility: 1,
    severity: 4,
    message,
    raw: message,
    ...extra,
  });
  const matching = (query: string) =>
    MESSAGES.filter((m) => matchesSearchQuery(makeLog(m), compileSearchQuery(query))).sort();
  const sorted = (list: string[]) => [...list].sort();

  // Same cases as TestSearchBooleanOperators in backend/tests/test_logs_api.py
  it.each([
    ['alpha OR bravo', ['alpha', 'bravo', 'alpha charlie', 'bravo charlie', 'alpha bravo', 'alpha bravo charlie']],
    ['alpha or bravo', ['alpha', 'bravo', 'alpha charlie', 'bravo charlie', 'alpha bravo', 'alpha bravo charlie']],
    ['charlie NOT alpha', ['charlie', 'bravo charlie']],
    ['charlie not alpha', ['charlie', 'bravo charlie']],
    ['alpha OR bravo charlie', ['alpha', 'alpha charlie', 'alpha bravo', 'alpha bravo charlie', 'bravo charlie']],
    ['alpha OR bravo AND charlie', ['alpha', 'alpha charlie', 'alpha bravo', 'alpha bravo charlie', 'bravo charlie']],
    ['alpha NOT bravo AND charlie', ['alpha charlie']],
    ['alpha NOT bravo charlie', ['alpha', 'alpha charlie', 'alpha bravo']],
    ['alpha charlie NOT bravo', ['alpha charlie']],
    ['alpha bravo OR charlie', ['alpha bravo', 'alpha bravo charlie', 'charlie', 'alpha charlie', 'bravo charlie']],
    ['alpha NOT bravo OR charlie', ['alpha', 'alpha charlie', 'charlie', 'bravo charlie', 'alpha bravo charlie']],
    ['alpha OR bravo NOT charlie', ['alpha', 'alpha charlie', 'alpha bravo', 'alpha bravo charlie', 'bravo']],
    ['(alpha OR bravo) AND charlie', ['alpha charlie', 'bravo charlie', 'alpha bravo charlie']],
    ['(alpha OR bravo) charlie', ['alpha charlie', 'bravo charlie', 'alpha bravo charlie']],
    ['charlie (alpha OR bravo)', ['alpha charlie', 'bravo charlie', 'alpha bravo charlie']],
    ['(alpha OR bravo) (charlie)', ['alpha charlie', 'bravo charlie', 'alpha bravo charlie']],
    ['(alpha OR bravo) msg:charlie', ['alpha charlie', 'bravo charlie', 'alpha bravo charlie']],
    ['"alpha bravo"', ['alpha bravo', 'alpha bravo charlie']],
    ['"alpha bravo" OR charlie', ['alpha bravo', 'alpha bravo charlie', 'charlie', 'alpha charlie', 'bravo charlie']],
  ])('%s', (query, expected) => {
    expect(matching(query)).toEqual(sorted(expected));
  });

  // Same cases as test_terms_match_word_starts_like_fts5 in backend/tests/test_logs_api.py
  const WORD_MESSAGES = [
    'cron job started',
    'crontab updated',
    'microns measured',
    'acronym list',
    'disk full on node',
    'full disk',
    'key=value pair',
    'pve-node2 up',
    'caf\u00e9 ouvert',
  ];
  it.each([
    ['cron', ['cron job started', 'crontab updated']],
    ['rons', []],
    ['microns OR acronym NOT cron', ['microns measured', 'acronym list']],
    ['msg:cron', ['cron job started', 'crontab updated']],
    ['disk full', ['disk full on node', 'full disk']],
    ['"disk full"', ['disk full on node']],
    ['"disk fu"', []],
    ['pve-node', ['pve-node2 up']],
    ['key=val', ['key=value pair']],
    ['cafe', ['caf\u00e9 ouvert']],
  ])('matches word starts like FTS5: %s', (query, expected) => {
    const matched = WORD_MESSAGES.filter((m) => matchesSearchQuery(makeLog(m), compileSearchQuery(query)));
    expect(sorted(matched)).toEqual(sorted(expected));
  });

  it('keeps the popover examples right: error OR timeout and auth NOT cron', () => {
    const q1 = compileSearchQuery('error OR timeout');
    expect(matchesSearchQuery(makeLog('disk error'), q1)).toBe(true);
    expect(matchesSearchQuery(makeLog('request timeout'), q1)).toBe(true);
    expect(matchesSearchQuery(makeLog('all good'), q1)).toBe(false);

    const q2 = compileSearchQuery('auth NOT cron');
    expect(matchesSearchQuery(makeLog('auth failure for root'), q2)).toBe(true);
    expect(matchesSearchQuery(makeLog('auth session opened by cron'), q2)).toBe(false);
    // The whole query appearing as text does not bypass NOT
    expect(matchesSearchQuery(makeLog('auth not cron'), q2)).toBe(false);

    const q3 = compileSearchQuery('(error OR timeout) app:sshd');
    expect(matchesSearchQuery(makeLog('read timeout', { app_name: 'sshd' }), q3)).toBe(true);
    expect(matchesSearchQuery(makeLog('disk error', { app_name: 'sshd' }), q3)).toBe(true);
    expect(matchesSearchQuery(makeLog('disk error', { app_name: 'nginx' }), q3)).toBe(false);
  });

  it('combines column filters with OR and NOT', () => {
    const nginxOnNas = makeLog('worker started', { app_name: 'nginx', source_alias: 'nas' });
    const sshdOnPve = makeLog('session opened', { app_name: 'sshd', source_alias: 'pve-node2' });
    expect(matchesSearchQuery(nginxOnNas, compileSearchQuery('app:nginx OR app:sshd'))).toBe(true);
    expect(matchesSearchQuery(sshdOnPve, compileSearchQuery('app:nginx OR app:sshd'))).toBe(true);
    expect(matchesSearchQuery(sshdOnPve, compileSearchQuery('host:pve-node2 NOT app:sshd'))).toBe(false);
    expect(matchesSearchQuery(nginxOnNas, compileSearchQuery('msg:"worker started" NOT host:pve-node2'))).toBe(true);
  });

  it('matches a group beside a term with punctuation, and keeps text glued to a bracket as words, as history search does', () => {
    const q = compileSearchQuery('(failed OR invalid) user=root');
    expect(matchesSearchQuery(makeLog('invalid user=root'), q)).toBe(true);
    expect(matchesSearchQuery(makeLog('failed user=admin'), q)).toBe(false);
    // error(5) is pasted log text, not a group: no AND, so the query is not an expression
    expect(compileSearchQuery('error(5)').expr).toBeNull();
    expect(compileSearchQuery('error (5)').expr).not.toBeNull();
  });

  it('reads a query that is not a valid expression as plain words, operators included, as history search does', () => {
    // Trailing or leading operators and unbalanced brackets are not valid expressions
    expect(matchesSearchQuery(makeLog('disk error'), compileSearchQuery('error OR'))).toBe(false);
    expect(matchesSearchQuery(makeLog('error or warning'), compileSearchQuery('error OR'))).toBe(true);
    expect(matchesSearchQuery(makeLog('cron job ran'), compileSearchQuery('NOT cron'))).toBe(false);
    expect(matchesSearchQuery(makeLog('not a cron job'), compileSearchQuery('NOT cron'))).toBe(true);
    expect(matchesSearchQuery(makeLog('disk error'), compileSearchQuery('(error'))).toBe(true);
    expect(matchesSearchQuery(makeLog('disk error'), compileSearchQuery('error OR OR timeout'))).toBe(false);
    // No column filters in plain words: app:nginx is the words app and nginx
    expect(matchesSearchQuery(makeLog('nginx up'), compileSearchQuery('app:nginx OR'))).toBe(false);
  });
});

describe('compileSearchQuery', () => {
  const log: LogEntry = { ...sampleLog };

  it('compiles the query once and matches like the string form', () => {
    const compiled = compileSearchQuery('app:nginx timeout');
    expect(compiled.terms).toEqual(['app:nginx', 'timeout']);
    expect(matchesSearchQuery(log, compiled)).toBe(true);
    expect(matchesSearchQuery(log, 'app:nginx timeout')).toBe(true);
    expect(matchesSearchQuery(log, compileSearchQuery('app:postgres'))).toBe(false);
    expect(matchesSearchQuery(log, compileSearchQuery('  '))).toBe(true);
  });
});

describe('Quick Filter and empty-state helpers', () => {
  it('rankQuickFilterChips orders by count, then alphabetically, and caps the list', () => {
    const counts = { b: 5, a: 5, c: 9, d: 1 };
    expect(rankQuickFilterChips(['d', 'c', 'b', 'a', 'e'], counts, [], 3)).toEqual(['c', 'a', 'b']);
    expect(rankQuickFilterChips(['x', 'w'], {}, [])).toEqual(['w', 'x']);
  });

  it('rankQuickFilterChips appends selected values that fell outside the cap, once', () => {
    expect(rankQuickFilterChips(['a', 'b', 'c'], { a: 3, b: 2, c: 1 }, ['c', 'a', 'c'], 2)).toEqual(['a', 'b', 'c']);
    expect(rankQuickFilterChips(['a'], {}, ['zz'], 6)).toEqual(['a', 'zz']);
  });

  it('countQuickFilterVolumes counts hosts by alias (falling back to IP) and apps', () => {
    const base = sampleLog;
    const counts = countQuickFilterVolumes([
      base,
      { ...base, id: 2 },
      { ...base, id: 3, source_alias: '', source_ip: '10.0.0.9', app_name: 'sshd' },
    ]);
    expect(counts.hosts).toEqual({ 'homelab-host': 2, '10.0.0.9': 1 });
    expect(counts.apps).toEqual({ nginx: 2, sshd: 1 });
  });

  it('counts and ranks names that clash with object properties like any other name', () => {
    const base = sampleLog;
    const counts = countQuickFilterVolumes([
      { ...base, id: 1, app_name: 'constructor' },
      { ...base, id: 2, app_name: 'constructor' },
      { ...base, id: 3, app_name: 'toString' },
    ]);
    expect(counts.apps.constructor).toBe(2);
    expect(rankQuickFilterChips(['toString', 'constructor', 'valueOf'], counts.apps, [])).toEqual([
      'constructor',
      'toString',
      'valueOf',
    ]);
  });

  it('hasActiveLogFilters spots any search, severity, host, app or time filter', () => {
    expect(hasActiveLogFilters({})).toBe(false);
    expect(hasActiveLogFilters({ query: '  ', sources: [], apps: [] })).toBe(false);
    expect(hasActiveLogFilters({ query: 'x' })).toBe(true);
    expect(hasActiveLogFilters({ severity_max: 0 })).toBe(true);
    expect(hasActiveLogFilters({ sources: ['h'] })).toBe(true);
    expect(hasActiveLogFilters({ source: 'h' })).toBe(true);
    expect(hasActiveLogFilters({ app_name: ['a'] })).toBe(true);
    expect(hasActiveLogFilters({ from: '1h' })).toBe(true);
    expect(hasActiveLogFilters({ to: '2026-10-13T12:00:00Z' })).toBe(true);
  });
});

describe('Console host and app filter lists', () => {
  it('reads hosts and apps from the list form, else from the single form', () => {
    expect(hostFilterList({ sources: ['a', 'b'], source: 'c' })).toEqual(['a', 'b']);
    expect(hostFilterList({ sources: [], source: 'a, b' })).toEqual(['a', 'b']);
    expect(hostFilterList({ source: ['a'] })).toEqual(['a']);
    expect(hostFilterList({})).toEqual([]);
    expect(appFilterList({ app_name: 'nginx' })).toEqual(['nginx']);
    expect(appFilterList({ apps: ['x'], app_name: 'y' })).toEqual(['x']);
  });

  it('turns a saved view in the single form into lists and leaves other filters alone', () => {
    expect(withHostAppLists({ query: 'disk', source: 'pve1,pve2', app_name: 'kernel' })).toEqual({
      query: 'disk',
      sources: ['pve1', 'pve2'],
      apps: ['kernel'],
    });
    expect(withHostAppLists({ severity_max: 3 })).toEqual({ severity_max: 3 });
    expect(withHostAppLists({ sources: [] })).toEqual({ sources: [] });
  });

  it('sets hosts or apps and drops the single form, so a cleared filter stays cleared', () => {
    expect(withHosts({ source: 'a', from: '1h' }, [])).toEqual({ sources: [], from: '1h' });
    expect(withApps({ app_name: 'x' }, ['y'])).toEqual({ apps: ['y'] });
    expect(toggleListValue(['a', 'b'], 'a')).toEqual(['b']);
    expect(toggleListValue(['a'], 'b')).toEqual(['a', 'b']);
  });

  it('renames selected hosts and returns the same filters when none is renamed', () => {
    const filters = { sources: ['old', 'other'] };
    expect(renameFilterHosts(filters, { old: 'new' })).toEqual({ sources: ['new', 'other'] });
    expect(renameFilterHosts(filters, { gone: 'x' })).toBe(filters);
  });
});

describe('mergeRowsInTimeOrder', () => {
  const row = (id: number, timestamp: string) =>
    prepareLogEntry({ ...sampleLog, id, timestamp });

  it('adds the missing logs and keeps the list newest first, ties by id', () => {
    const logs = [row(3, '2026-09-03T14:30:20Z'), row(1, '2026-09-03T14:30:00Z')];
    const merged = mergeRowsInTimeOrder(
      logs,
      [{ ...sampleLog, id: 1, timestamp: '2026-09-03T14:30:00Z' }, { ...sampleLog, id: 2, timestamp: '2026-09-03T14:30:00Z' }],
      (entries) => entries.map((e) => prepareLogEntry(e)),
    );
    expect(merged.map((l) => l.id)).toEqual([3, 2, 1]);
  });

  it('returns the same list when every log is already in it', () => {
    const logs = [row(1, '2026-09-03T14:30:00Z')];
    expect(mergeRowsInTimeOrder(logs, [sampleLog].map((l) => ({ ...l, id: 1 })), (e) => e.map((x) => prepareLogEntry(x)))).toBe(logs);
  });
});

describe('diffSources', () => {
  const endpoint = (id: number, source_alias: string) => ({ id, source_alias }) as DockerEndpoint;

  it('maps renamed and removed aliases and retires the old names', () => {
    const change = diffSources({ '10.0.0.1': 'nas', '10.0.0.2': 'old-pi' }, { '10.0.0.1': 'storage' }, [], [], []);
    expect(change.hostReplacements).toEqual({ nas: 'storage', 'old-pi': '10.0.0.2', '10.0.0.1': 'storage' });
    expect([...change.retiredHosts].sort()).toEqual(['10.0.0.1', 'nas', 'old-pi']);
  });

  it('renames syslog rows by address and leaves Docker rows to their Docker host', () => {
    const change = diffSources(
      { '10.0.0.1': 'nas' },
      {},
      [endpoint(1, 'docker'), endpoint(2, 'remote-a')],
      [endpoint(1, 'unraid'), endpoint(2, 'remote-b')],
      [],
    );
    const syslogRow = prepareLogEntry({ ...sampleLog, source_ip: '10.0.0.1', source_alias: 'nas' });
    const primaryRow = prepareLogEntry({ ...sampleLog, source_ip: 'docker', source_alias: 'docker' });
    const remoteRow = prepareLogEntry({ ...sampleLog, source_ip: '10.0.0.1', source_alias: 'remote-a' });
    expect(change.remapRow(syslogRow).source_alias).toBe('10.0.0.1');
    expect(change.remapRow(primaryRow).source_alias).toBe('unraid');
    expect(change.remapRow(remoteRow).source_alias).toBe('remote-b');
    expect(change.hostReplacements).toMatchObject({ docker: 'unraid', 'remote-a': 'remote-b' });
  });

  it('tells Docker rows by their source kind when they have one', () => {
    const change = diffSources({}, { '10.0.0.1': 'nas' }, [endpoint(2, 'tower')], [endpoint(2, 'tower')], []);
    // A container row under a name no Docker host uses any more, and a syslog row named like a Docker host
    const containerRow = prepareLogEntry({ ...sampleLog, source_ip: '10.0.0.1', source_alias: 'old-host', source_kind: 'docker' });
    const syslogRow = prepareLogEntry({ ...sampleLog, source_ip: '10.0.0.1', source_alias: 'tower', source_kind: 'syslog' });
    expect(change.remapRow(containerRow).source_alias).toBe('old-host');
    expect(change.remapRow(syslogRow).source_alias).toBe('nas');
  });
});

describe('isDockerRow', () => {
  const docker = new Set(['tower']);

  it('follows the source kind when the row has one', () => {
    expect(isDockerRow({ source_ip: '10.0.0.1', source_kind: 'docker' }, 'anything', docker)).toBe(true);
    expect(isDockerRow({ source_ip: 'docker', source_kind: 'syslog' }, 'tower', docker)).toBe(false);
  });

  it('falls back to the Docker host names for logs stored before 1.4.0', () => {
    expect(isDockerRow({ source_ip: '10.0.0.1', source_kind: null }, 'tower', docker)).toBe(true);
    expect(isDockerRow({ source_ip: 'docker' }, 'x', docker)).toBe(true);
    expect(isDockerRow({ source_ip: '10.0.0.1' }, 'nas', docker)).toBe(false);
  });

  it('gives a syslog row named like a Docker host its address alias', () => {
    const row = prepareLogEntry({ ...sampleLog, source_ip: '10.0.0.1', source_alias: 'tower', source_kind: 'syslog' }, { '10.0.0.1': 'nas' }, undefined, docker);
    expect(row.source_alias).toBe('nas');
  });
});

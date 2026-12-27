// The Console with a pattern filter on: the volume chart's note, and pages read from the server's cursor.
import { screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { LiveLogStream } from '../components/logs/LiveLogStream.tsx';
import * as logsApi from '../api/logs.ts';
import * as dropRulesApi from '../api/dropRules.ts';
import * as patternsApi from '../api/patterns.ts';
import { renderWithContext, sampleLogs, setupConsoleMocks } from './liveLogStreamSetup.tsx';
import { makeDropRule, makeLogListResult, makePatternSummary } from './apiFixtures.ts';
import { ApiError } from '../api/client.ts';

vi.mock('@tanstack/react-virtual', async () => (await import('./liveLogStreamVirtualizer.ts')).virtualizerMock);

const detail = {
  id: 7, app_name: 'nginx', template: 'GET <*> 200', sample_message: 'GET /a 200', is_overflow: false,
  first_seen: '2026-12-10T10:00:00+00:00', last_seen: '2026-12-10T11:00:00+00:00', min_severity: 6, total_count: 3,
  last_24h_count: 3,
};

describe('Console with a pattern filter', () => {
  setupConsoleMocks();
  beforeEach(() => {
    vi.spyOn(patternsApi, 'fetchPatternDetail').mockResolvedValue(detail);
    vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue([]);
    window.localStorage.clear();
  });

  it('shows the pattern\'s volume chart when no text search is on', async () => {
    const histogram = vi.spyOn(logsApi, 'fetchLogHistogram');
    window.localStorage.setItem('logshed.console.histogram.v1', 'true');
    window.history.replaceState(null, '', '/?pattern=7');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    expect(await screen.findByTestId('volume-histogram')).toBeInTheDocument();
    await waitFor(() => expect(histogram).toHaveBeenCalledWith(expect.objectContaining({ pattern_id: 7 }), expect.anything()));
    expect(screen.queryByTestId('histogram-pattern-note')).toBeNull();
  });

  it('shows a note in place of the chart with a text search too, and Clear search brings the chart back', async () => {
    window.localStorage.setItem('logshed.console.histogram.v1', 'true');
    window.history.replaceState(null, '', '/?q=timeout&pattern=7');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    const note = await screen.findByTestId('histogram-pattern-note');
    expect(note).toHaveTextContent('cannot combine a text search with a pattern filter');
    expect(screen.queryByTestId('volume-histogram')).toBeNull();
    fireEvent.click(within(note).getByRole('button', { name: 'Clear search' }));
    expect(await screen.findByTestId('volume-histogram')).toBeInTheDocument();
    await waitFor(() => expect(new URLSearchParams(window.location.search).get('q')).toBeNull());
  });

  it('reads further from the cursor when a page stopped at its scan limit', async () => {
    const fetchLogs = vi.spyOn(logsApi, 'fetchLogs')
      .mockResolvedValueOnce(makeLogListResult({
        logs: [], total: 0, total_capped: true, limit: 500,
        next_before_ts: '2026-12-10T09:00:00+00:00', next_before_id: 41, pattern_scanned: 20000,
      }))
      .mockResolvedValue(makeLogListResult({ logs: [sampleLogs[0]], total: 1, limit: 500 }));
    window.history.replaceState(null, '', '/?pattern=7');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    const note = await screen.findByTestId('pattern-scan-note');
    expect(note).toHaveTextContent('20,000 logs at a time');
    fireEvent.click(screen.getByRole('button', { name: 'Look further' }));
    await waitFor(() => expect(fetchLogs).toHaveBeenCalledTimes(2));
    expect(fetchLogs.mock.calls[1][0]).toMatchObject({ pattern_id: 7, before_ts: '2026-12-10T09:00:00+00:00', before_id: 41 });
    expect(fetchLogs.mock.calls[1][0]).not.toHaveProperty('offset');
    await waitFor(() => expect(screen.queryByTestId('pattern-scan-note')).toBeNull());
  });

  it('says so when a linked pattern no longer exists', async () => {
    vi.spyOn(patternsApi, 'fetchPatternDetail').mockRejectedValue(new ApiError(404, 'Pattern not found'));
    window.history.replaceState(null, '', '/?pattern=123');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    expect(await screen.findByTestId('pattern-missing-note')).toHaveTextContent('no longer exists');
    expect(screen.getByTestId('active-pattern-banner')).not.toHaveTextContent('#123');
  });

  it('pushes browser history on pattern click so browser Back returns to Patterns view', async () => {
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [
        makePatternSummary({
          id: 7,
          app_name: 'nginx',
          template: 'GET <*> 200',
          sample_message: 'GET /a 200',
          count: 3,
          total_count: 3,
          first_seen: '2026-12-10T10:00:00+00:00',
          last_seen: '2026-12-10T11:00:00+00:00',
          host_count: 1,
          hosts: ['homelab-host'],
        }),
      ],
      total: 1,
      total_logs: 3,
      limit: 100,
      offset: 0,
      sparkline_buckets: 24,
      sparkline_start: null,
      sparkline_end: null,
    });
    const pushSpy = vi.spyOn(window.history, 'pushState');
    window.history.replaceState(null, '', '/');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    const toggle = await screen.findByTestId('console-view-toggle');
    fireEvent.click(within(toggle).getByRole('button', { name: 'Patterns' }));
    const rows = await screen.findAllByTestId('pattern-row');
    await waitFor(() => expect(window.location.search).toBe('?view=patterns'));

    fireEvent.click(rows[0]);
    expect(pushSpy).toHaveBeenCalledWith(null, '', '/?view=patterns');
    expect(await screen.findByTestId('active-pattern-banner')).toBeInTheDocument();
    await waitFor(() => expect(window.location.search).toBe('?pattern=7'));

    // Browser Back restores the ?view=patterns URL and dispatches popstate
    window.history.replaceState(null, '', '/?view=patterns');
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(await screen.findByTestId('patterns-view')).toBeInTheDocument();
    expect(screen.queryByTestId('active-pattern-banner')).toBeNull();
    pushSpy.mockRestore();
  });

  it('clears the active pattern filter when toggling back to Patterns view', async () => {
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [],
      total: 0,
      total_logs: 0,
      limit: 100,
      offset: 0,
      sparkline_buckets: 24,
      sparkline_start: null,
      sparkline_end: null,
    });
    window.history.replaceState(null, '', '/?pattern=7');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    expect(await screen.findByTestId('active-pattern-banner')).toBeInTheDocument();

    const toggle = screen.getByTestId('console-view-toggle');
    fireEvent.click(within(toggle).getByRole('button', { name: 'Patterns' }));
    expect(await screen.findByTestId('patterns-view')).toBeInTheDocument();
    await waitFor(() => expect(window.location.search).toBe('?view=patterns'));
  });

  it('opens Patterns on the last day\'s errors, newest first, from the daily digest\'s link', async () => {
    const fetchPatterns = vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [],
      total: 0,
      total_logs: 0,
      limit: 100,
      offset: 0,
      sparkline_buckets: 24,
      sparkline_start: null,
      sparkline_end: null,
    });
    // As format_digest_body (daily_digest.py) writes it
    window.history.replaceState(
      null, '', '/?view=patterns&psort=first_seen%3Adesc&severity=3&time=2026-12-13T08%3A00%3A00.123456%2B00%3A00',
    );
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    expect(await screen.findByTestId('patterns-view')).toBeInTheDocument();
    await waitFor(() => expect(fetchPatterns).toHaveBeenCalled());
    expect(fetchPatterns.mock.calls[0][0]).toMatchObject({
      sort: 'first_seen', order: 'desc', severity_max: 3, from: '2026-12-13T08:00:00.123456+00:00',
    });
  });

  it('preserves Patterns sort order across clicking a pattern and returning with browser Back', async () => {
    const fetchPatterns = vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [
        makePatternSummary({
          id: 7,
          app_name: 'nginx',
          template: 'GET <*> 200',
          sample_message: 'GET /a 200',
          count: 3,
          total_count: 3,
          first_seen: '2026-12-10T10:00:00+00:00',
          last_seen: '2026-12-10T11:00:00+00:00',
          host_count: 1,
          hosts: ['homelab-host'],
        }),
      ],
      total: 1,
      total_logs: 3,
      limit: 100,
      offset: 0,
      sparkline_buckets: 24,
      sparkline_start: null,
      sparkline_end: null,
    });
    const pushSpy = vi.spyOn(window.history, 'pushState');
    window.history.replaceState(null, '', '/?view=patterns');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await screen.findAllByTestId('pattern-row');

    // Change Sort to Last seen
    fireEvent.click(screen.getByRole('button', { name: 'Sort: Most frequent' }));
    fireEvent.click(screen.getByRole('option', { name: 'Last seen' }));
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get('psort')).toBe('last_seen:desc'),
    );
    await waitFor(() =>
      expect(fetchPatterns).toHaveBeenLastCalledWith(
        expect.objectContaining({ sort: 'last_seen', order: 'desc' }),
        expect.anything(),
      ),
    );

    // Click the pattern: pushes the Patterns URL (with psort) before switching to Logs
    const rows = await screen.findAllByTestId('pattern-row');
    fireEvent.click(rows[0]);
    expect(pushSpy).toHaveBeenCalledWith(null, '', '/?view=patterns&psort=last_seen%3Adesc');
    expect(await screen.findByTestId('active-pattern-banner')).toBeInTheDocument();
    await waitFor(() => expect(window.location.search).toBe('?pattern=7'));

    // Browser Back restores ?view=patterns&psort=last_seen%3Adesc and keeps Last seen selected
    window.history.replaceState(null, '', '/?view=patterns&psort=last_seen%3Adesc');
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    expect(await screen.findByTestId('patterns-view')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sort: Last seen' })).toBeInTheDocument();
    await waitFor(() =>
      expect(fetchPatterns).toHaveBeenLastCalledWith(
        expect.objectContaining({ sort: 'last_seen', order: 'desc' }),
        expect.anything(),
      ),
    );
    pushSpy.mockRestore();
  });

  it('a rule saved from a pattern\'s Drop rule button turns it into Edit rule, which edits that rule', async () => {
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [makePatternSummary({ id: 7, app_name: 'nginx', template: 'GET <*> 200', sample_message: 'GET /a 200', count: 3, hosts: ['nas'], host_count: 1 })],
      total: 1, total_logs: 3, limit: 100, offset: 0, sparkline_buckets: 24, sparkline_start: null, sparkline_end: null,
    });
    const rule = makeDropRule({ id: 5, name: 'Drop noisy nginx pattern', app_pattern: 'nginx', message_pattern: '^GET', is_regex: true, pattern_template: 'GET <*> 200' });
    const list = vi.mocked(dropRulesApi.fetchDropRules);
    const create = vi.spyOn(dropRulesApi, 'createDropRule').mockImplementation(async () => {
      list.mockResolvedValue([rule]);
      return rule;
    });
    const update = vi.spyOn(dropRulesApi, 'updateDropRule').mockImplementation(async () => {
      list.mockResolvedValue([{ ...rule, is_enabled: false }]);
      return { ...rule, is_enabled: false };
    });
    window.history.replaceState(null, '', '/?view=patterns');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    const [row] = await screen.findAllByTestId('pattern-row');

    fireEvent.click(within(row).getByRole('button', { name: 'Drop rule for nginx: GET <*> 200' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Create Rule' }));
    fireEvent.click(await within(row).findByRole('button', { name: 'Edit rule for nginx: GET <*> 200' }));
    expect(create).toHaveBeenCalledTimes(1);

    const dialog = await screen.findByRole('dialog', { name: 'Edit Ingestion Drop Rule' });
    expect(within(dialog).getByDisplayValue('Drop noisy nginx pattern')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('checkbox', { name: 'Rule active' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));
    expect(await within(row).findByText('Drop disabled')).toBeInTheDocument();
    // Turning it off keeps the pattern on the rule
    expect(update).toHaveBeenCalledWith(5, expect.objectContaining({ is_enabled: false, pattern_template: 'GET <*> 200' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('Drop rule on an old pattern starts from the newer one and says why, then shows that rule', async () => {
    const newer = { id: 8, template: '[Jobs]: Starting <*>', sample_message: '[Jobs]: Starting 5', removed: '[info]', wider: false };
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [makePatternSummary({ id: 7, app_name: 'seerr', template: '[info] [Jobs]: Starting <*>', sample_message: '[info][Jobs]: Starting 1', count: 3, hosts: ['nas'], host_count: 1, newer_pattern: newer })],
      total: 1, total_logs: 3, limit: 100, offset: 0, sparkline_buckets: 24, sparkline_start: null, sparkline_end: null,
    });
    const detail = vi.mocked(patternsApi.fetchPatternDetail);
    const { pattern } = patternsApi.templateToDropRule(newer.template, newer.sample_message);
    const rule = makeDropRule({ id: 5, name: 'Jobs', app_pattern: 'seerr', message_pattern: pattern, is_regex: true, pattern_template: newer.template });
    const create = vi.spyOn(dropRulesApi, 'createDropRule').mockImplementation(async () => {
      vi.mocked(dropRulesApi.fetchDropRules).mockResolvedValue([rule]);
      return rule;
    });
    window.history.replaceState(null, '', '/?view=patterns');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    const [row] = await screen.findAllByTestId('pattern-row');
    fireEvent.click(within(row).getByRole('button', { name: /^Drop rule for seerr/ }));
    expect(await screen.findByTestId('newer-pattern-note')).toHaveTextContent('LogShed now stores these lines without [info] at the start.');
    expect(screen.getByTestId('log-pattern')).not.toHaveTextContent('[info]');
    expect(detail).toHaveBeenCalledWith(8, expect.anything());
    fireEvent.click(screen.getByRole('button', { name: 'Create Rule' }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ message_pattern: pattern, pattern_template: newer.template })));
    expect(await within(row).findByText('Drop enabled')).toBeInTheDocument();
    fireEvent.click(await within(row).findByRole('button', { name: /^Edit rule for seerr/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Edit Ingestion Drop Rule' });
    expect(within(dialog).queryByTestId('newer-pattern-note')).toBeNull();
  });

  it('Edit rule on an old pattern whose own rule is out of date opens it filled in from the newer pattern', async () => {
    const newer = { id: 8, template: '[Jobs]: Starting <*>', sample_message: '[Jobs]: Starting 5', removed: '[info]', wider: true };
    const template = '[info] [Jobs]: Starting <*>';
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [makePatternSummary({ id: 7, app_name: 'seerr', template, count: 3, hosts: ['nas'], host_count: 1, newer_pattern: newer })],
      total: 1, total_logs: 3, limit: 100, offset: 0, sparkline_buckets: 24, sparkline_start: null, sparkline_end: null,
    });
    vi.mocked(dropRulesApi.fetchDropRules).mockResolvedValue([
      makeDropRule({ id: 5, name: 'Jobs', app_pattern: 'seerr', message_pattern: 'x', is_regex: true, pattern_template: template, newer_pattern: newer }),
    ]);
    window.history.replaceState(null, '', '/?view=patterns');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    const [row] = await screen.findAllByTestId('pattern-row');
    fireEvent.click(await within(row).findByRole('button', { name: /^Edit rule for seerr/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Edit Ingestion Drop Rule' });
    expect(within(dialog).getByTestId('newer-pattern-note')).toHaveTextContent('It also covers lines the old pattern did not.');
    expect(within(dialog).getByTestId('log-pattern')).not.toHaveTextContent('[info]');
  });
});

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent, act, within } from '@testing-library/react';
import { PatternsView } from '../components/logs/PatternsView.tsx';
import { TemplateText } from '../components/logs/TemplateText.tsx';
import * as dropRulesApi from '../api/dropRules.ts';
import * as patternsApi from '../api/patterns.ts';
import { hasFixedWord, templateToDropRule } from '../api/patterns.ts';
import type { DropRule, PatternListResponse, PatternSummary } from '../types.ts';
import { makeDropRule, makePatternSummary } from './apiFixtures.ts';

const samplePattern: PatternSummary = makePatternSummary({
  id: 42,
  app_name: 'nginx',
  template: 'GET <*> status=<*>',
  sample_message: 'GET /api/items/123 status=200',
  is_overflow: false,
  count: 150,
  total_count: 300,
  first_seen: '2026-12-09T10:00:00Z',
  last_seen: '2026-12-10T12:00:00Z',
  min_severity: 6,
  host_count: 1,
  hosts: ['nas'],
  sparkline: Array(24).fill(0).map((_, i) => (i === 23 ? 150 : 0)),
});

const overflowPattern: PatternSummary = makePatternSummary({
  id: 99,
  app_name: 'noisy',
  template: '<*>',
  sample_message: 'random unique line',
  is_overflow: true,
  count: 12,
  total_count: 12,
  first_seen: '2026-12-10T11:00:00Z',
  last_seen: '2026-12-10T12:00:00Z',
  min_severity: 5,
  host_count: 1,
  hosts: ['pve'],
  sparkline: Array(24).fill(0),
});

const mockResponse: PatternListResponse = {
  patterns: [samplePattern, overflowPattern],
  total: 2,
  total_logs: 162,
  limit: 100,
  offset: 0,
  sparkline_buckets: 24,
  sparkline_start: '2026-12-09T13:00:00Z',
  sparkline_end: '2026-12-10T12:00:00Z',
};

describe('hasFixedWord', () => {
  it.each([
    ['<*> <*> <*>', false],
    ['<*>, [<**>] <**>', false],
    ['<*> <*>: Info: <*> <*>', false],
    ['[WARN] <*>', false],
    ['<*>: Info: Web <*> <*>', true],
    ['<*> port=<*>', true],
    ['<*> \u00fcber<*>', true],
    ['<*> closed', true],
    ['---- <*>', true],
  ])('%s -> %s', (template, expected) => {
    expect(hasFixedWord(template)).toBe(expected);
  });
});

describe('templateToDropRule', () => {
  // Drop rules' regular expressions are matched case-insensitively against the whole message
  const drops = (template: string, message: string, sample?: string) => {
    const rule = templateToDropRule(template, sample);
    expect(rule.isRegex).toBe(true);
    return new RegExp(rule.pattern, 'i').test(message);
  };

  it('builds an expression of the words anchored to the first line, each <*> the rest of a word', () => {
    expect(templateToDropRule('Connection from <*> port=<*> closed').pattern).toBe(
      '^\\s*Connection\\s+from\\s+\\S+\\s+port=\\S+\\s+closed[^\\S\\n]*(?:\\n|$)',
    );
    expect(templateToDropRule('[homeassistant.mqtt] Publish <*>').pattern).toBe(
      '^\\s*\\[homeassistant\\.mqtt\\]\\s+Publish\\s+\\S+[^\\S\\n]*(?:\\n|$)',
    );
  });

  it('matches a plain line and a JSON line when the sample is empty, as its log was deleted', () => {
    const template = 'login by <*> failed';
    expect(drops(template, 'login by ann failed', '')).toBe(true);
    expect(drops(template, '{"level":"warn","msg":"login by ann failed"}', '')).toBe(true);
    expect(drops(template, 'the login by ann failed', '')).toBe(false);
    expect(drops(template, 'login by ann failed twice', '')).toBe(false);
  });

  it('matches a [<**>] bracketed span and a bare <**> across spaces, while <*> stays one word', () => {
    const poster = '[Info] MediaCoverService: Downloading Poster for <*> [<**>] <*>';
    expect(templateToDropRule(poster).pattern).toContain('\\[[^\\]]+\\]');
    // The miner split the adjacent brackets, so the rule matches them with or without a space
    expect(drops(poster, '[Info] MediaCoverService: Downloading Poster for [481220][Who The Hell Is Hamish?] https://x/1.jpg')).toBe(true);
    expect(drops(poster, '[Info] MediaCoverService: Downloading Poster for [12] [Up] https://x/2.jpg')).toBe(true);
    expect(drops(poster, '[Info] MediaCoverService: Downloading Poster for [12] Up Again https://x/2.jpg')).toBe(false);
    const removing = 'Removing item, Type: Movie, Path: <**>, Id: <*>';
    expect(drops(removing, 'Removing item, Type: Movie, Path: /data/movies/Sense and Sensibility (2026)/Sense and Sensibility (2026) - WEBDL-2160p.mkv, Id: 5f3a9c')).toBe(true);
    expect(drops(removing, 'Removing item, Type: Movie, Path: /data/Heat.mkv, Id: 0a1b')).toBe(true);
    expect(drops(removing, 'Removing item, Type: Movie, Path: /data/Heat.mkv, Id: 0a1b extra')).toBe(false);
    expect(drops('Connection from <*> closed', 'Connection from two hosts closed')).toBe(false);
    expect(templateToDropRule('<**> <*>')).toEqual({ pattern: '*', isRegex: false });
  });

  it('matches a quoted "<**>" JSON value up to its closing quote', () => {
    const overseerr = '[Notifications]: Sending notification(s) for MEDIA_AUTO_APPROVED {"subject":"<**>"}';
    expect(templateToDropRule(overseerr).pattern).toBe(
      '^\\s*\\[Notifications\\]:\\s+Sending\\s+notification\\(s\\)\\s+for\\s+MEDIA_AUTO_APPROVED\\s+\\{"subject":"(?:[^"\\\\]|\\\\.)+"\\}[^\\S\\n]*(?:\\n|$)',
    );
    const line = (subject: string) => `[Notifications]: Sending notification(s) for MEDIA_AUTO_APPROVED {"subject":"${subject}"}`;
    for (const title of ['Spaceballs: The New One (2027)', 'Up', 'The Lord of the Rings', 'Say \\"Hi\\" Again']) {
      expect(drops(overseerr, line(title))).toBe(true);
    }
    expect(drops(overseerr, line('Up"} {"subject":"Down'))).toBe(false);
    expect(drops(overseerr, '[Notifications]: Sending notification(s) for MEDIA_AUTO_APPROVED {"subject":""}')).toBe(false);
  });

  it('does not match a longer line or a longer last word', () => {
    expect(drops('Connection closed', 'Connection closed by 10.0.0.1 port 22')).toBe(false);
    expect(drops('Connection closed', 'Connection closed: auth failed')).toBe(false);
    expect(drops('<*> ok', 'Request okay')).toBe(false);
    expect(drops('Connection closed', 'Connection closed  \nTraceback follows')).toBe(true);
    expect(drops('Disk full', '{"msg":"Disk full on sda"}', '{"msg":"Disk full"}')).toBe(false);
    expect(drops('Disk full', '{"msg":"Disk full\\nmore"}', '{"msg":"Disk full"}')).toBe(true);
    expect(drops('Disk full', '{"msg":"No Disk full"}', '{"msg":"Disk full"}')).toBe(false);
  });

  it('does not match inside another word', () => {
    expect(drops('<*> ok', 'token invalid')).toBe(false);
    expect(drops('<*> ok', 'Request ok')).toBe(true);
  });

  it('matches lines with runs of spaces or tabs between words', () => {
    expect(drops('INFO [main] Started <*>', 'INFO  [main]\tStarted server')).toBe(true);
  });

  it('matches the first line only, and a JSON line inside its message field', () => {
    expect(drops('Disk full', 'Something else\nDisk full')).toBe(false);
    expect(drops('Disk full on <*>', '{"level":"warn","msg":"Disk full on sda"}', '{"msg":"Disk full on sdb"}')).toBe(true);
  });

  it('gives the plain * for a template with no fixed word, so the dialog asks first', () => {
    expect(templateToDropRule('<*> <*>')).toEqual({ pattern: '*', isRegex: false });
  });

  it('matches its own template, which the dialog uses as the sample when a rule is edited', () => {
    for (const template of [
      '[Info] MediaCoverService: Downloading <*> for [<**>] [<**>] <*>',
      'Imported [<**>] from <**>, Id: <*>',
      'sent {"subject":"<**>","id":<*>}',
      'Connection from <*> port=<*> closed',
      '[homeassistant.mqtt] Publish <*>',
    ]) {
      const { pattern, isRegex } = templateToDropRule(template);
      expect(isRegex).toBe(true);
      expect(new RegExp(pattern, 'i').test(template)).toBe(true);
    }
  });

  it('stays within the length a rule takes', () => {
    const template = Array.from({ length: 80 }, (_, i) => `word${'x'.repeat(20)}${i}`).join(' ');
    const { pattern } = templateToDropRule(template);
    expect(pattern.length).toBeLessThanOrEqual(1000);
    expect(new RegExp(pattern, 'i').test(template)).toBe(true);
    expect(new RegExp(pattern, 'i').test(`${template} and more`)).toBe(true);
  });
});

describe('TemplateText', () => {
  it('shows <*> and <**> as chips, and says what <**> stands for on hover', async () => {
    render(<TemplateText template="Poster for <*> [<**>] done" />);
    expect(screen.getByText('<*>')).toBeInTheDocument();
    const multi = screen.getByText('<**>');
    expect(multi.textContent).toBe('<**>');
    fireEvent.pointerEnter(multi, { pointerType: 'mouse' });
    expect(await screen.findByText(/Several words/)).toBeInTheDocument();
  });
});

describe('PatternsView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue([]);
  });

  it('renders fetched patterns, selects a pattern on click, and opens drop rule action', async () => {
    const fetchSpy = vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);
    const onSelectPattern = vi.fn();
    const onCreateDropRule = vi.fn();

    render(
      <PatternsView
        filters={{ sources: ['nas'] }}
        onSelectPattern={onSelectPattern}
        onCreateDropRule={onCreateDropRule} onEditDropRule={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getAllByTestId('pattern-row')).toHaveLength(2);
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      expect.objectContaining({ sources: ['nas'], sort: 'count', order: 'desc' }),
      expect.anything(),
    );

    // Desktop row shows host and app; mobile card shows app (host)
    const firstRow = screen.getAllByTestId('pattern-row')[0];
    expect(firstRow).toHaveTextContent('nas');
    expect(firstRow).toHaveTextContent('nginx');
    const firstCardCheck = screen.getAllByTestId('pattern-card')[0];
    expect(firstCardCheck).toHaveTextContent('nginx (nas)');

    // Click the first pattern template button (desktop row) fires once
    const templateBtn = firstRow.querySelector('button');
    expect(templateBtn).not.toBeNull();
    fireEvent.click(templateBtn!);
    expect(onSelectPattern).toHaveBeenCalledTimes(1);
    expect(onSelectPattern).toHaveBeenCalledWith(samplePattern);

    // Click the app/count cell on the desktop row selects the pattern
    onSelectPattern.mockClear();
    fireEvent.click(firstRow.querySelector('[title="nginx"]')!);
    expect(onSelectPattern).toHaveBeenCalledTimes(1);
    expect(onSelectPattern).toHaveBeenCalledWith(samplePattern);

    // Click the card header on the mobile card selects the pattern
    onSelectPattern.mockClear();
    const firstCard = screen.getAllByTestId('pattern-card')[0];
    fireEvent.click(firstCard.firstElementChild!);
    expect(onSelectPattern).toHaveBeenCalledTimes(1);
    expect(onSelectPattern).toHaveBeenCalledWith(samplePattern);

    // Click "Drop rule" button on the first pattern (overflow row hides it) does not select the pattern
    onSelectPattern.mockClear();
    const dropBtns = screen.getAllByRole('button', { name: /drop rule/i });
    expect(dropBtns.length).toBeGreaterThanOrEqual(1);
    fireEvent.click(dropBtns[0]);
    expect(onCreateDropRule).toHaveBeenCalledWith(samplePattern);
    expect(onSelectPattern).not.toHaveBeenCalled();

    // Selecting text on a row does not navigate
    onSelectPattern.mockClear();
    const selSpy = vi.spyOn(window, 'getSelection').mockReturnValue({
      isCollapsed: false,
      toString: () => 'nginx',
    } as unknown as Selection);
    try {
      fireEvent.click(firstRow.querySelector('[title="nginx"]')!);
      expect(onSelectPattern).not.toHaveBeenCalled();
    } finally {
      selSpy.mockRestore();
    }
    expect(screen.queryByTestId('patterns-note')).toBeNull();
    const helpBtn = screen.getByRole('button', { name: 'About pattern counts' });
    expect(helpBtn).toBeInTheDocument();
    const descId = helpBtn.getAttribute('aria-describedby');
    expect(descId).toBeTruthy();
    const helpText = document.getElementById(descId!)?.textContent ?? '';
    expect(helpText).toContain('15-minute blocks');
    expect(helpText).toContain('whole hours for logs over 2 days old');
    expect(helpText).toContain('Search matches pattern text');
  });

  it('shows empty state when no patterns match', async () => {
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

    render(
      <PatternsView
        filters={{}}
        onSelectPattern={vi.fn()}
        onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/no patterns match the current filters/i)).toBeInTheDocument();
    });
  });

  it('fetches again when the Not chip changes, as for the other filters', async () => {
    const fetchSpy = vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);
    const props = { onSelectPattern: vi.fn(), onCreateDropRule: vi.fn(), onEditDropRule: vi.fn() };
    const { rerender } = render(<PatternsView filters={{ exclude_apps: ['a', 'b'] }} {...props} />);
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
    expect(fetchSpy.mock.calls[0][0]).toMatchObject({ exclude_apps: ['a', 'b'] });

    rerender(<PatternsView filters={{}} {...props} />);
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
    expect(fetchSpy.mock.calls[1][0]?.exclude_apps).toBeUndefined();

    rerender(<PatternsView filters={{ exclude_sources: ['pve-node1'] }} {...props} />);
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(3));
    expect(fetchSpy.mock.calls[2][0]).toMatchObject({ exclude_sources: ['pve-node1'] });
  });

  it('marks a badge whose worst logs a severity rule changed, naming what they were sent as, unless markers are off', async () => {
    const rewritten = makePatternSummary({ id: 5, app_name: 'nginx', template: 'Upstream timed out', min_severity: 6, rewritten_from: [3, 4] });
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({ ...mockResponse, patterns: [rewritten, samplePattern] });
    const { rerender } = render(<PatternsView filters={{}} onSelectPattern={vi.fn()} onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()} />);
    const rows = await screen.findAllByTestId('pattern-row');
    expect(within(rows[0]).getByTestId('severity-rewrite-marker')).toBeInTheDocument();
    expect(within(rows[0]).getByTestId('severity-badge')).toHaveAttribute(
      'title', 'Info (Level 6) - Set by a severity rule for some of these logs (sent as Error or Warning)',
    );
    expect(within(rows[1]).queryByTestId('severity-rewrite-marker')).toBeNull();
    rerender(<PatternsView filters={{}} showRewriteMarkers={false} onSelectPattern={vi.fn()} onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()} />);
    expect(within(screen.getAllByTestId('pattern-row')[0]).queryByTestId('severity-rewrite-marker')).toBeNull();
  });

  it('Load more drops a repeated row and a page that ends after the filters changed', async () => {
    const pattern = (id: number): PatternSummary => ({ ...samplePattern, id, template: `Line ${id} <*>` });
    const first: PatternListResponse = { ...mockResponse, patterns: [pattern(1), pattern(2)], total: 4 };
    // Counts moved between the pages: row 2 comes again
    const second: PatternListResponse = { ...mockResponse, patterns: [pattern(2), pattern(3)], total: 4, offset: 2 };
    const fetchSpy = vi.spyOn(patternsApi, 'fetchPatterns')
      .mockResolvedValueOnce(first)
      .mockResolvedValueOnce(second);
    const props = { onSelectPattern: vi.fn(), onCreateDropRule: vi.fn(), onEditDropRule: vi.fn() };
    const { rerender } = render(<PatternsView filters={{}} {...props} />);
    await waitFor(() => expect(screen.getAllByTestId('pattern-row')).toHaveLength(2));
    fireEvent.click(screen.getByRole('button', { name: /load more/i }));
    await waitFor(() => expect(screen.getAllByTestId('pattern-row')).toHaveLength(3));

    // A Load more still waiting when the filters change: its rows never reach the new list
    let finishStale: (value: PatternListResponse) => void = () => {};
    fetchSpy.mockReset();
    fetchSpy
      .mockResolvedValueOnce(first)
      .mockImplementationOnce(() => new Promise((resolve) => { finishStale = resolve; }))
      .mockResolvedValueOnce({ ...mockResponse, patterns: [pattern(7)], total: 1 });
    rerender(<PatternsView filters={{ apps: ['a'] }} {...props} />);
    await waitFor(() => expect(screen.getAllByTestId('pattern-row')).toHaveLength(2));
    fireEvent.click(screen.getByRole('button', { name: /load more/i }));
    rerender(<PatternsView filters={{ apps: ['b'] }} {...props} />);
    await waitFor(() => expect(screen.getAllByTestId('pattern-row')).toHaveLength(1));
    finishStale(second);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getAllByTestId('pattern-row')).toHaveLength(1);
  });

  it('Load more waits while new filters reload, so it never adds a page at the old offset', async () => {
    const pattern = (id: number): PatternSummary => ({ ...samplePattern, id, template: `Line ${id} <*>` });
    const first: PatternListResponse = { ...mockResponse, patterns: [pattern(1), pattern(2)], total: 4 };
    let finishReload: (value: PatternListResponse) => void = () => {};
    const fetchSpy = vi.spyOn(patternsApi, 'fetchPatterns')
      .mockResolvedValueOnce(first)
      .mockImplementationOnce(() => new Promise((resolve) => { finishReload = resolve; }))
      .mockResolvedValue({ ...mockResponse, patterns: [pattern(9)], total: 4, offset: 2 });
    const props = { onSelectPattern: vi.fn(), onCreateDropRule: vi.fn(), onEditDropRule: vi.fn() };
    const { rerender } = render(<PatternsView filters={{}} {...props} />);
    await waitFor(() => expect(screen.getAllByTestId('pattern-row')).toHaveLength(2));

    rerender(<PatternsView filters={{ apps: ['a'] }} {...props} />);
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
    const loadMore = screen.queryByRole('button', { name: /load more/i });
    if (loadMore) {
      expect(loadMore).toBeDisabled();
      fireEvent.click(loadMore);
    }
    expect(fetchSpy).toHaveBeenCalledTimes(2);

    await act(async () => finishReload({ ...mockResponse, patterns: [pattern(5), pattern(6)], total: 4 }));
    expect(screen.getAllByTestId('pattern-row')).toHaveLength(2);
    expect(screen.getByRole('button', { name: /load more/i })).toBeEnabled();
  });

  it('uses solid monospace Logs-style column headings and supports resizing Host, App, Activity, Count, First Seen, and Last Seen columns', async () => {
    window.localStorage.clear();
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);
    render(
      <PatternsView
        filters={{}}
        onSelectPattern={vi.fn()}
        onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()}
      />,
    );
    const header = await screen.findByTestId('patterns-table-header');
    expect(header.className).toContain('bg-canvas');
    expect(header.className).not.toContain('bg-canvas/40');
    expect(header.className).toContain('font-mono');
    expect(header.className).toContain('text-[11px]');

    const actionsCell = header.lastElementChild as HTMLElement;
    expect(actionsCell.textContent).toBe('ACTIONS');
    expect(actionsCell.className).not.toContain('text-right');

    const hostHandle = screen.getByRole('separator', { name: 'Resize Host column' });
    const appHandle = screen.getByRole('separator', { name: 'Resize App column' });
    const activityHandle = screen.getByRole('separator', { name: 'Resize Activity column' });
    const countHandle = screen.getByRole('separator', { name: 'Resize Count column' });
    const firstSeenHandle = screen.getByRole('separator', { name: 'Resize First Seen column' });
    const lastSeenHandle = screen.getByRole('separator', { name: 'Resize Last Seen column' });
    expect(hostHandle).toHaveAttribute('aria-valuenow', '130');
    expect(appHandle).toHaveAttribute('aria-valuenow', '130');
    expect(activityHandle).toHaveAttribute('aria-valuenow', '108');
    expect(activityHandle).toHaveAttribute('aria-valuemin', '108');
    expect(countHandle).toHaveAttribute('aria-valuenow', '84');
    expect(firstSeenHandle).toHaveAttribute('aria-valuenow', '156');
    expect(lastSeenHandle).toHaveAttribute('aria-valuenow', '156');

    // Activity and Count headers are left-aligned
    expect(activityHandle.parentElement?.className).not.toContain('justify-end');
    expect(countHandle.parentElement?.className).not.toContain('justify-end');

    fireEvent.keyDown(hostHandle, { key: 'ArrowRight' });
    expect(hostHandle).toHaveAttribute('aria-valuenow', '138');
    expect(window.localStorage.getItem('logshed.patterns.columnWidths.v1')).toContain('"host":138');
    expect(screen.queryByRole('button', { name: 'Reset widths' })).toBeNull();

    // Right-of-1fr columns widen when their left handle moves left
    fireEvent.keyDown(countHandle, { key: 'ArrowLeft' });
    expect(countHandle).toHaveAttribute('aria-valuenow', '92');

    fireEvent.doubleClick(hostHandle);
    fireEvent.doubleClick(countHandle);
    expect(hostHandle).toHaveAttribute('aria-valuenow', '130');
    expect(countHandle).toHaveAttribute('aria-valuenow', '84');
    expect(window.localStorage.getItem('logshed.patterns.columnWidths.v1')).toBeNull();
  });

  it('rounds pattern share to whole percent at or above 1% and keeps one decimal below 1%', async () => {
    const makeRow = (id: number, count: number): PatternSummary => ({
      ...mockResponse.patterns[0],
      id,
      template: `row ${id}`,
      count,
    });
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      ...mockResponse,
      total: 3,
      total_logs: 1000,
      patterns: [makeRow(1, 56), makeRow(2, 5), makeRow(3, 10)],
    });
    render(<PatternsView filters={{}} onSelectPattern={vi.fn()} onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()} />);
    const rows = await screen.findAllByTestId('pattern-row');
    expect(rows[0]).toHaveTextContent('6%');
    expect(rows[0]).not.toHaveTextContent('5.6%');
    expect(rows[1]).toHaveTextContent('0.5%');
    expect(rows[2]).toHaveTextContent('1%');
    expect(rows[2]).not.toHaveTextContent('1.0%');
  });

  it('places mobile card count/share before the sparkline and shows relative Last seen with full timestamp tooltip', async () => {
    const fixedNow = new Date('2026-12-10T12:10:00Z').getTime();
    vi.spyOn(Date, 'now').mockReturnValue(fixedNow);
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);

    render(
      <PatternsView
        filters={{}}
        timeZone="UTC"
        onSelectPattern={vi.fn()}
        onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()}
      />,
    );

    const cards = await screen.findAllByTestId('pattern-card');
    const firstCard = cards[0];

    // Right side of card header: count/share span comes before the sparkline SVG
    const headerRow = firstCard.firstElementChild as HTMLElement;
    const rightGroup = headerRow.lastElementChild as HTMLElement;
    const children = Array.from(rightGroup.children);
    expect(children).toHaveLength(2);
    expect(children[0].tagName).toBe('SPAN');
    expect(children[0]).toHaveTextContent('150(93%)');
    expect(children[1].tagName.toLowerCase()).toBe('svg');

    // Footer shows relative Last seen with exact server-timezone timestamp in its tooltip
    const lastSeenEl = Array.from(firstCard.querySelectorAll('span')).find((el) =>
      el.textContent?.startsWith('Last seen '),
    );
    expect(lastSeenEl).toBeTruthy();
    expect(lastSeenEl).toHaveTextContent('Last seen 10 min ago');
    const descId = lastSeenEl?.getAttribute('aria-describedby');
    expect(descId).toBeTruthy();
    expect(document.getElementById(descId!)?.textContent).toBe('Last seen 2026-12-10 12:00:00');
  });

  it('keeps the sub-header single-row on mobile with Refresh hidden, Sort label screen-reader-only, and listbox right-aligned', async () => {
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);
    render(
      <PatternsView
        filters={{}}
        onSelectPattern={vi.fn()}
        onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()}
      />,
    );

    await screen.findAllByTestId('pattern-row');

    const refreshBtn = screen.getByRole('button', { name: 'Refresh patterns' });
    expect(refreshBtn.parentElement?.className).toContain('hidden');
    expect(refreshBtn.parentElement?.className).toContain('md:inline-flex');

    const sortBtn = screen.getByRole('button', { name: 'Sort: Most frequent' });
    const sortLabel = sortBtn.querySelector('[id$="-label"]');
    expect(sortLabel?.className).toContain('max-md:sr-only');

    fireEvent.click(sortBtn);
    const listbox = screen.getByRole('listbox');
    expect(listbox.className).toContain('right-0');
    expect(listbox.className).not.toContain('left-0');
  });

  it('balances mobile card vertical padding without inflating the footer for the Drop rule touch target', async () => {
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);
    render(
      <PatternsView
        filters={{}}
        onSelectPattern={vi.fn()}
        onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()}
      />,
    );

    const cards = await screen.findAllByTestId('pattern-card');
    expect(cards[0].className).toContain('py-2');
    const mobileDropBtn = cards[0].lastElementChild?.querySelector('button');
    expect(mobileDropBtn?.className).toContain('max-md:-my-2');
    // Overflow card keeps the same balanced padding without a Drop rule button
    expect(cards[1].className).toContain('py-2');
    expect(cards[1].lastElementChild?.querySelector('button')).toBeNull();
  });

  it('refreshes mobile relative Last seen every 30 s and omits the tooltip when falling back on an unparseable timestamp', async () => {
    vi.useFakeTimers();
    try {
      const start = new Date('2026-12-10T12:00:40Z').getTime();
      vi.setSystemTime(start);
      vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
        ...mockResponse,
        patterns: [
          samplePattern,
          { ...overflowPattern, last_seen: 'not-a-timestamp' },
        ],
      });

      render(
        <PatternsView
          filters={{}}
          timeZone="UTC"
          onSelectPattern={vi.fn()}
          onCreateDropRule={vi.fn()} onEditDropRule={vi.fn()}
        />,
      );

      await act(async () => {
        await Promise.resolve();
      });

      const cards = screen.getAllByTestId('pattern-card');
      expect(cards[0].lastElementChild).toHaveTextContent('Last seen 40s ago');

      // Advance 30 s so the 30 s interval updates the relative time to 1 min ago
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(cards[0].lastElementChild).toHaveTextContent('Last seen 1 min ago');

      // Unparseable timestamp falls back to plain Last ... without a redundant tooltip
      const fallbackSpan = cards[1].lastElementChild?.querySelector('span');
      expect(fallbackSpan).toHaveTextContent('Last not-a-timestamp');
      expect(fallbackSpan?.getAttribute('aria-describedby')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  describe('a pattern with a drop rule', () => {
    const TEMPLATE = samplePattern.template;
    const fromPattern = (fields: Partial<DropRule>) =>
      makeDropRule({ name: 'Drop nginx', app_pattern: 'nginx', message_pattern: '^GET', is_regex: true, pattern_template: TEMPLATE, ...fields });
    const show = async (rules: DropRule[], patterns = [samplePattern, overflowPattern]) => {
      vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({ ...mockResponse, patterns });
      vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue(rules);
      const onCreateDropRule = vi.fn();
      const onEditDropRule = vi.fn();
      const props = { filters: {}, onSelectPattern: vi.fn(), onCreateDropRule, onEditDropRule };
      const { rerender } = render(<PatternsView {...props} />);
      const [row] = await screen.findAllByTestId('pattern-row');
      await act(async () => {});
      return { row, card: screen.getAllByTestId('pattern-card')[0], onCreateDropRule, onEditDropRule, rerender, props };
    };

    it('has a badge and an Edit rule button that opens the rule, on rows and cards', async () => {
      const rule = fromPattern({ id: 5 });
      const { row, card, onCreateDropRule, onEditDropRule } = await show([rule]);
      for (const box of [row, card]) {
        expect(within(box).getByText('Drop enabled')).toBeInTheDocument();
        const button = within(box).getByRole('button', { name: `Edit rule for nginx: ${TEMPLATE}` });
        expect(button).toHaveTextContent(/^Edit rule$/);
        onEditDropRule.mockClear();
        fireEvent.click(button);
        await waitFor(() => expect(onEditDropRule).toHaveBeenCalledExactlyOnceWith(rule));
      }
      expect(onCreateDropRule).not.toHaveBeenCalled();
      // The overflow row has neither
      expect(within(screen.getAllByTestId('pattern-row')[1]).queryByText(/rule/i)).toBeNull();
    });

    it('offers no Drop rule on a pattern of placeholders only, but still edits a rule it has', async () => {
      const wildcards = { ...samplePattern, template: '<*> <*> <*>' };
      const { row, card, rerender, props } = await show([], [wildcards]);
      for (const box of [row, card]) expect(within(box).queryByRole('button', { name: /rule/i })).toBeNull();
      vi.mocked(dropRulesApi.fetchDropRules).mockResolvedValue([fromPattern({ pattern_template: '<*> <*> <*>' })]);
      rerender(<PatternsView {...props} dropRulesVersion={1} />);
      expect(await within(row).findByRole('button', { name: /^Edit rule for/ })).toBeInTheDocument();
    });

    it('says when the rule is turned off, and still edits it', async () => {
      const { row, card } = await show([fromPattern({ is_enabled: false })]);
      for (const box of [row, card]) {
        expect(within(box).getByText('Drop disabled')).toBeInTheDocument();
        expect(within(box).getByRole('button', { name: /^Edit rule for nginx/ })).toBeInTheDocument();
      }
    });

    it('picks an enabled rule first, then the first in the rules\' order', async () => {
      const off = fromPattern({ id: 1, is_enabled: false });
      const on = fromPattern({ id: 2 });
      const { row, onEditDropRule } = await show([off, on, fromPattern({ id: 3 })]);
      fireEvent.click(within(row).getByRole('button', { name: /^Edit rule/ }));
      await waitFor(() => expect(onEditDropRule).toHaveBeenCalledWith(on));
    });

    it('picks the first of several rules that are all off', async () => {
      const first = fromPattern({ id: 8, is_enabled: false });
      const { row, onEditDropRule } = await show([first, fromPattern({ id: 2, is_enabled: false })]);
      fireEvent.click(within(row).getByRole('button', { name: /^Edit rule/ }));
      await waitFor(() => expect(onEditDropRule).toHaveBeenCalledWith(first));
    });

    it('opens the rule as it is now, the held copy when that cannot be read, and nothing once it is deleted', async () => {
      const held = fromPattern({ id: 5, dropped_count: 0 });
      const { row, onCreateDropRule, onEditDropRule } = await show([held]);
      const press = () => fireEvent.click(within(row).getByRole('button', { name: /^Edit rule/ }));

      vi.mocked(dropRulesApi.fetchDropRules).mockRejectedValue(new Error('offline'));
      press();
      await waitFor(() => expect(onEditDropRule).toHaveBeenLastCalledWith(held));

      const now = { ...held, dropped_count: 812, is_enabled: false };
      vi.mocked(dropRulesApi.fetchDropRules).mockResolvedValue([now]);
      press();
      await waitFor(() => expect(onEditDropRule).toHaveBeenLastCalledWith(now));
      expect(within(row).getByText('Drop disabled')).toBeInTheDocument();

      onEditDropRule.mockClear();
      vi.mocked(dropRulesApi.fetchDropRules).mockResolvedValue([]);
      press();
      expect(await within(row).findByRole('button', { name: /^Drop rule for/ })).toBeInTheDocument();
      expect(onEditDropRule).not.toHaveBeenCalled();
      expect(onCreateDropRule).not.toHaveBeenCalled();
    });

    it.each([
      ['no app list', { app_pattern: null }, true],
      ['its app in a list, in another case', { app_pattern: 'cron, NGINX' }, true],
      ['a wildcard that holds its app', { app_pattern: 'ngin*' }, true],
      ['another app', { app_pattern: 'nginx-proxy' }, false],
      ['another template', { pattern_template: 'GET <*>' }, false],
      ['no template (written by hand, or its expression edited)', { pattern_template: null }, false],
    ])('matches a rule with %s: %s -> %s', async (_name, fields, matches) => {
      const { row, onCreateDropRule } = await show([fromPattern(fields)]);
      const button = within(row).getByRole('button', { name: matches ? /^Edit rule for/ : /^Drop rule for/ });
      if (matches) return;
      expect(within(row).getByText('Drop rule')).toBeInTheDocument();
      expect(within(row).queryByText('Drop enabled')).not.toBeInTheDocument();
      fireEvent.click(button);
      expect(onCreateDropRule).toHaveBeenCalledWith(samplePattern);
    });

    it('reads the rules again when one is saved and on Refresh, and keeps the last ones when that fails', async () => {
      const { row, rerender, props } = await show([]);
      expect(within(row).getByRole('button', { name: /^Drop rule for/ })).toBeInTheDocument();
      vi.mocked(dropRulesApi.fetchDropRules).mockResolvedValue([fromPattern({})]);
      rerender(<PatternsView {...props} dropRulesVersion={1} />);
      expect(await within(row).findByRole('button', { name: /^Edit rule for/ })).toBeInTheDocument();
      vi.mocked(dropRulesApi.fetchDropRules).mockRejectedValue(new Error('offline'));
      fireEvent.click(screen.getByRole('button', { name: 'Refresh patterns' }));
      await waitFor(() => expect(dropRulesApi.fetchDropRules).toHaveBeenCalledTimes(3));
      await act(async () => {});
      expect(within(screen.getAllByTestId('pattern-row')[0]).getByRole('button', { name: /^Edit rule for/ })).toBeInTheDocument();
    });
  });
});

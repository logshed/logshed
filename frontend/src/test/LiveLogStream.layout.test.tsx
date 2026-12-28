// Layout on desktop and phones, timestamps, and the empty-list states.
import { screen, fireEvent, waitFor, act, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { LiveLogStream } from '../components/logs/LiveLogStream.tsx';
import { onboardingLoggerCommand } from '../components/logs/ConsoleEmptyState.tsx';
import { formatStreamTimestamp } from '../utils/formatters.ts';
import * as settingsApi from '../api/settings.ts';
import * as logsApi from '../api/logs.ts';
import * as clipboardModule from '../utils/clipboard.ts';
import { MockEventSource, sampleLogs, renderWithContext, setupConsoleMocks, setupStreamMocks, setupConsoleControlsMocks } from './liveLogStreamSetup.tsx';
import { makeLogFacetsResponse, makeLogListResult, makeSystemSettings } from './apiFixtures.ts';
import { getAllByTooltip, getByTooltip, queryByTooltip } from './tooltipQueries.ts';

vi.mock('@tanstack/react-virtual', async () => (await import('./liveLogStreamVirtualizer.ts')).virtualizerMock);

describe('Console layout and time display', () => {
  setupConsoleMocks();

  it('displays Screen Buffer label and clear screen buffer tooltip', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText(/Screen Buffer:/)).toBeInTheDocument();
    });

    const trashBtn = getByTooltip(document.body, 'Clear screen buffer (clears browser view only; does not delete logs from disk)');
    expect(trashBtn).toBeInTheDocument();
  });

  it('does not render the redundant Maximize2 row action button', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({ ai_enabled: true }));
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Ensure Maximize2 "Inspect Detail & Context" button is absent
    expect(queryByTooltip(document.body, 'Inspect Detail & Context')).toBeNull();
    // Verify "Explain with AI" is present (AI is on)
    await waitFor(() => expect(getAllByTooltip(document.body, 'Explain with AI').length).toBeGreaterThan(0));
  });

  it('formats timestamps and renders UTC + received_at tooltip', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Check tooltip on the timestamp cell
    const expectedTime = formatStreamTimestamp(sampleLogs[0].timestamp, sampleLogs[0].received_at);
    const timestampEl = screen.getByText(expectedTime);
    expect(timestampEl).toBeInTheDocument();
    expect(timestampEl.getAttribute('title')).toContain(sampleLogs[0].timestamp);
    expect(timestampEl.getAttribute('title')).toContain(sampleLogs[0].received_at);
  });

  it('renders mobile card with app_name (host_name) on top line and timestamp at bottom', async () => {
    // Mock matchMedia to simulate mobile viewport
    window.matchMedia = vi.fn().mockImplementation((query) => ({
      matches: query.includes('767px'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    expect(screen.getAllByText('(homelab-host)').length).toBeGreaterThan(0);
    // The message breaks at spaces first, so an address such as 203.0.113.77 is not cut mid-word
    const message = screen.getByText('Nginx upstream connection timeout');
    expect(message).toHaveClass('wrap-anywhere', 'line-clamp-2', 'h-8');
    expect(message).not.toHaveClass('break-all');
  });

  it('on a phone, uses an icon-only auto-scroll toggle, omits the Search button, and puts secondary actions in the overflow menu', async () => {
    window.matchMedia = vi.fn().mockImplementation((query) => ({
      matches: query.includes('767px'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });
    expect(screen.queryByText('Scroll')).toBeNull();
    expect(screen.queryByText('Auto-Scroll ON')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Search now' })).toBeNull();

    // Logs/Patterns toggle sits beside the search input on mobile, and placeholder is compact
    const searchInput = screen.getByLabelText('Search logs');
    expect(searchInput).toHaveAttribute('placeholder', 'Search logs');
    const toggle = screen.getByTestId('console-view-toggle');
    expect(toggle.parentElement).toContainElement(searchInput);

    // Compact icon-only Pause/Play toggle
    const pauseBtn = screen.getByRole('button', { name: 'Pause auto-scroll' });
    expect(pauseBtn).toHaveAttribute('aria-pressed', 'true');
    expect(getByTooltip(document.body, 'Auto-scroll is on: click to pause')).toBe(pauseBtn);
    fireEvent.click(pauseBtn);
    expect(screen.getByRole('button', { name: 'Resume auto-scroll' })).toHaveAttribute('aria-pressed', 'false');

    // Inline Screen Buffer is absent on mobile (only lives inside the overflow menu)
    expect(screen.queryByText(/Screen Buffer:/)).toBeNull();

    // Overflow menu focuses first item, closes cleanly on backdrop click without click-through, and supports Arrow/Tab navigation
    const overflowBtn = screen.getByTestId('mobile-stream-overflow');
    fireEvent.click(overflowBtn);
    const backdrop = screen.getByTestId('mobile-stream-overflow-backdrop');
    // pointerdown on backdrop must not unmount it before click (prevents click-through and reopen)
    fireEvent.pointerDown(backdrop);
    expect(screen.getByTestId('mobile-stream-overflow-menu')).toBeInTheDocument();
    fireEvent.click(backdrop);
    expect(screen.queryByTestId('mobile-stream-overflow-menu')).toBeNull();
    expect(document.activeElement).toBe(overflowBtn);

    fireEvent.click(overflowBtn);
    const menu = screen.getByTestId('mobile-stream-overflow-menu');
    expect(menu).toHaveAttribute('data-no-pull-refresh');
    expect(within(menu).getByTestId('mobile-overflow-buffer')).toHaveTextContent(/Screen Buffer:/);
    const downloadItem = within(menu).getByRole('menuitem', { name: 'Download logs' });
    const clearItem = within(menu).getByRole('menuitem', { name: 'Clear screen buffer' });
    expect(document.activeElement).toBe(downloadItem);
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(clearItem);
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(document.activeElement).toBe(downloadItem);
    fireEvent.keyDown(menu, { key: 'Tab' });
    expect(screen.queryByTestId('mobile-stream-overflow-menu')).toBeNull();
    expect(document.activeElement).toBe(overflowBtn);

    // Reopen with ArrowDown and clear screen buffer
    fireEvent.keyDown(overflowBtn, { key: 'ArrowDown' });
    const reopenedMenu = screen.getByTestId('mobile-stream-overflow-menu');
    fireEvent.click(within(reopenedMenu).getByRole('menuitem', { name: 'Clear screen buffer' }));
    expect(screen.queryByTestId('mobile-stream-overflow-menu')).toBeNull();
    expect(document.activeElement).toBe(overflowBtn);

    // Download logs from overflow menu opens dialog and returns focus to overflow button on Escape
    fireEvent.click(overflowBtn);
    fireEvent.click(within(screen.getByTestId('mobile-stream-overflow-menu')).getByRole('menuitem', { name: 'Download logs' }));
    expect(await screen.findByRole('dialog', { name: 'Download Logs' })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Download Logs' })).toBeNull());
    expect(document.activeElement).toBe(overflowBtn);

    // Filters drawer no longer duplicates Download logs
    fireEvent.click(getByTooltip(document.body, 'Open filters drawer'));
    const drawer = await screen.findByRole('dialog', { name: 'Filter Logs' });
    expect(within(drawer).queryByRole('button', { name: 'Download logs' })).toBeNull();
  });

  it('keeps the Logs/Patterns toggle mounted in the filter row on desktop when switching views', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });
    const toggle = screen.getByTestId('console-view-toggle');
    expect(screen.getByRole('button', { name: 'Search now' })).toBeInTheDocument();
    expect(toggle).toBeInTheDocument();

    fireEvent.click(within(toggle).getByRole('button', { name: 'Patterns' }));
    expect(await screen.findByTestId('patterns-view')).toBeInTheDocument();
    // Same toggle element stays mounted; Logs-only stream controls unmount
    expect(screen.getByTestId('console-view-toggle')).toBe(toggle);
    expect(screen.queryByText(/Screen Buffer:/)).toBeNull();

    fireEvent.click(within(toggle).getByRole('button', { name: 'Logs' }));
    expect(screen.getByTestId('console-view-toggle')).toBe(toggle);
    expect(screen.getByText(/Screen Buffer:/)).toBeInTheDocument();
  });

  it('on a phone, puts the quick filters and stream controls on the Filters line, with no filter row while nothing filters', async () => {
    window.matchMedia = vi.fn().mockImplementation((query) => ({
      matches: query.includes('767px'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });
    const line = screen.getByTestId('search-bar-mobile-line');
    expect(line).toContainElement(getByTooltip(document.body, 'Open filters drawer'));
    expect(line).toContainElement(getByTooltip(document.body, 'Auto-scroll is on: click to pause'));
    expect(getAllByTooltip(document.body, 'Auto-scroll is on: click to pause')).toHaveLength(1);
    expect(screen.queryByText('Quick Filters:')).toBeNull();
    const hostChips = await screen.findAllByTestId('quick-filter-host');
    for (const chip of hostChips) expect(line).toContainElement(chip);
    expect(screen.queryByTestId('search-bar-filter-row')).toBeNull();

    // A chip sets a filter: the count and Reset get a row of their own, and the chips stay on the line
    fireEvent.click(hostChips[0]);
    const row = await screen.findByTestId('search-bar-filter-row');
    expect(row).toContainElement(getByTooltip(document.body, 'Reset all active filters'));
    expect(line).not.toContainElement(getByTooltip(document.body, 'Reset all active filters'));
    for (const chip of screen.getAllByTestId('quick-filter-host')) expect(line).toContainElement(chip);
  });

  it('on a desktop, keeps the quick filters in their own band under the search bar', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });
    expect(screen.getByText('Quick Filters:')).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Quick filters' })).toBeNull();
    expect(screen.getByTestId('search-bar-mobile-line')).not.toContainElement(
      getByTooltip(document.body, 'Auto-scroll is on: click to pause')
    );
  });
});

describe('Console time zone', () => {
  const { renderStream } = setupStreamMocks();

  it('re-formats loaded rows when the server time zone arrives after the first page', async () => {
    let resolveSettings: (s: any) => void = () => {};
    vi.spyOn(settingsApi, 'fetchSettings').mockImplementation(
      () => new Promise((resolve) => { resolveSettings = resolve; })
    );
    renderStream();
    const log = sampleLogs[0];
    const browserText = formatStreamTimestamp(log.timestamp, log.received_at);
    await waitFor(() => expect(screen.getByText(browserText)).toBeInTheDocument());

    // UTC+14: differs from any browser zone the suite runs in
    const tz = 'Pacific/Kiritimati';
    await act(async () => {
      resolveSettings({ server_timezone: tz, server_tz_name: 'LINT' });
    });
    const serverText = formatStreamTimestamp(log.timestamp, log.received_at, tz);
    expect(serverText).not.toBe(browserText);
    await waitFor(() => expect(screen.getByText(serverText)).toBeInTheDocument());
  });
});

describe('Console empty states', () => {
  const { emptyFacets, renderStream, mockSettings, mockLogs, waitForRows } = setupConsoleControlsMocks();

  describe('empty states', () => {
    it('shows "No logs match the current filters." with a Clear filters button when filters match nothing', async () => {
      mockSettings({});
      window.history.replaceState(null, '', '/?q=nothing-matches');
      const fetchSpy = mockLogs([]);
      renderStream();
      expect(await screen.findByText('No logs match the current filters.')).toBeInTheDocument();
      expect(screen.queryByText('No logs yet')).toBeNull();

      fetchSpy.mockResolvedValue(makeLogListResult({ logs: [...sampleLogs], total: sampleLogs.length, limit: 500, offset: 0 }));
      fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
      await waitForRows();
      expect(window.location.search).toBe('');
      expect(fetchSpy).toHaveBeenLastCalledWith(
        expect.not.objectContaining({ query: expect.anything() }),
        expect.anything()
      );
    });

    it('prefers the filters message even when the database has no logs', async () => {
      mockSettings({});
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(emptyFacets);
      window.history.replaceState(null, '', '/?severity=2');
      mockLogs([]);
      renderStream();
      expect(await screen.findByText('No logs match the current filters.')).toBeInTheDocument();
      expect(screen.queryByText('No logs yet')).toBeNull();
    });

    it('shows "Waiting for new logs..." when the buffer is empty but the database has logs', async () => {
      mockSettings({});
      mockLogs([]);
      renderStream();
      expect(await screen.findByText('Waiting for new logs...')).toBeInTheDocument();
      await act(async () => {});
      expect(screen.queryByText('No logs yet')).toBeNull();
    });

    it('shows "Waiting for new logs..." after Clear buffer', async () => {
      mockSettings({});
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(emptyFacets);
      renderStream();
      await waitForRows();
      fireEvent.click(getByTooltip(document.body, /Clear screen buffer/i));
      expect(screen.getByText('Waiting for new logs...')).toBeInTheDocument();
      expect(screen.queryByText('No logs yet')).toBeNull();
    });

    it('shows the listening port from settings in the first-run card', async () => {
      mockSettings({ syslog_port: 5140 });
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(emptyFacets);
      mockLogs([]);
      const copySpy = vi.spyOn(clipboardModule, 'copyToClipboard').mockResolvedValue(true);
      renderStream({});

      expect(
        await screen.findByText(
          'LogShed listens for syslog on port 5140 (UDP and TCP) inside the container. Point your devices at the host port you mapped to it.'
        )
      ).toBeInTheDocument();
      expect(screen.getByText('logger -n <logshed-host> -P 5140 "Hello from LogShed"')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /Copy/ }));
      await waitFor(() => expect(copySpy).toHaveBeenCalledWith('logger -n <logshed-host> -P 5140 "Hello from LogShed"'));
    });

    it('names the syslog TLS port in the first-run card while that listener is on', async () => {
      mockSettings({ syslog_port: 1514, syslog_tls_port: 6514 });
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(emptyFacets);
      mockLogs([]);
      renderStream({});

      expect(
        await screen.findByText(
          'LogShed listens for syslog on port 1514 (UDP and TCP) inside the container. Point your devices at the host port you mapped to it. Syslog over TLS listens on port 6514 (TCP).'
        )
      ).toBeInTheDocument();
    });

    it('shows the first-run card on a new install, where the facets already list the Primary Docker host', async () => {
      mockSettings({});
      // Configured hosts are listed before they log; only apps come from stored rows
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({ ...emptyFacets, sources: ['docker'] }));
      mockLogs([]);
      renderStream({});

      expect(await screen.findByRole('heading', { name: 'No logs yet' })).toBeInTheDocument();
    });

    it('shows the first-run card when the database has no logs at all', async () => {
      // Settings cannot be read, so the card names the default port
      vi.spyOn(settingsApi, 'fetchSettings').mockRejectedValue(new Error('unavailable'));
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(emptyFacets);
      mockLogs([]);
      const copySpy = vi.spyOn(clipboardModule, 'copyToClipboard').mockResolvedValue(true);
      const onOpenSourcesSettings = vi.fn();
      renderStream({ onOpenSourcesSettings });

      expect(await screen.findByRole('heading', { name: 'No logs yet' })).toBeInTheDocument();
      expect(
        screen.getByText(
          'LogShed listens for syslog on port 1514 (UDP and TCP) inside the container by default. Point your devices at the host port you mapped to it.'
        )
      ).toBeInTheDocument();
      expect(screen.getByText(onboardingLoggerCommand())).toBeInTheDocument();
      expect(onboardingLoggerCommand()).toBe('logger -n <logshed-host> -P 1514 "Hello from LogShed"');
      expect(screen.getByRole('link', { name: 'Guides for routers, NAS and servers' })).toHaveAttribute(
        'href',
        'https://docs.logshed.dev/#send-logs-from'
      );
      expect(screen.queryByText('Waiting for new logs...')).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: /Copy/ }));
      await waitFor(() => expect(copySpy).toHaveBeenCalledWith(onboardingLoggerCommand()));
      expect(await screen.findByText('Copied')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Set up Docker hosts' }));
      expect(onOpenSourcesSettings).toHaveBeenCalledTimes(1);
    });

    it('replaces the first-run card with the stream once a live log arrives', async () => {
      mockSettings({});
      vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(emptyFacets);
      mockLogs([]);
      renderStream();
      await screen.findByText('No logs yet');
      const es = MockEventSource.instances[MockEventSource.instances.length - 1];
      act(() => es.emit('log', { ...sampleLogs[0], id: 900, message: 'First ever log' }));
      await screen.findByText('First ever log');
      expect(screen.queryByText('No logs yet')).toBeNull();
    });

    it('decides the first-run card from an unfiltered history page while the facets are still loading', async () => {
      mockSettings({});
      vi.spyOn(logsApi, 'fetchLogFacets').mockImplementation(() => new Promise(() => {}));
      mockLogs([]);
      renderStream();
      // An unfiltered page with a total of 0: the database is empty, whatever the facets say later
      expect(await screen.findByRole('heading', { name: 'No logs yet' })).toBeInTheDocument();
    });

    it('does not show the first-run card while a filtered search finds nothing and the facets are loading', async () => {
      mockSettings({});
      vi.spyOn(logsApi, 'fetchLogFacets').mockImplementation(() => new Promise(() => {}));
      mockLogs([]);
      window.history.replaceState(null, '', '/?q=nothing-matches');
      try {
        renderStream();
        expect(await screen.findByText('No logs match the current filters.')).toBeInTheDocument();
        expect(screen.queryByText('No logs yet')).toBeNull();
      } finally {
        window.history.replaceState(null, '', '/');
      }
    });
  });

  describe('first-load log volume chart callout', () => {
    beforeEach(() => {
      window.localStorage.clear();
    });

    it('shows the one-time callout on first load and remembers dismissal', async () => {
      const { unmount } = renderStream();
      expect(await screen.findByTestId('histogram-callout')).toBeInTheDocument();
      expect(screen.getByText('New: Log volume chart')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Dismiss new chart notice' }));
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();

      // Remounting does not show the callout again
      unmount();
      renderStream();
      await waitFor(() => expect(screen.getByRole('button', { name: 'Show the log volume chart' })).toBeInTheDocument());
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
    });

    it('opens the chart and clears the callout when clicking the chart button', async () => {
      vi.spyOn(logsApi, 'fetchLogHistogram').mockResolvedValue({
        range_from: '2026-03-28T11:00:00+00:00',
        range_to: '2026-03-28T12:00:00+00:00',
        min_bucket_seconds: null, counted_from: null, counted_to: null, uncounted_days: null,
        bucket_seconds: 1800,
        buckets: [],
      });
      renderStream();
      expect(await screen.findByTestId('histogram-callout')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Show the log volume chart' }));
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
      expect(await screen.findByTestId('volume-histogram')).toBeInTheDocument();
    });

    it('on a phone, shows the notice as a band above the log list instead of over the first row', async () => {
      window.matchMedia = vi.fn().mockImplementation((query) => ({
        matches: query.includes('767px'),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }));
      vi.spyOn(logsApi, 'fetchLogHistogram').mockResolvedValue({
        range_from: '2026-03-28T11:00:00+00:00',
        range_to: '2026-03-28T12:00:00+00:00',
        min_bucket_seconds: null, counted_from: null, counted_to: null, uncounted_days: null,
        bucket_seconds: 1800,
        buckets: [],
      });
      renderStream();
      const notice = await screen.findByTestId('histogram-callout');
      const firstRow = await screen.findByText('Nginx upstream connection timeout');
      // In the page flow before the list, not floating (fixed) in a portal on top of it
      expect(notice).not.toHaveClass('fixed');
      expect(notice.parentElement).not.toBe(document.body);
      expect(notice.compareDocumentPosition(firstRow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

      fireEvent.click(within(notice).getByRole('button', { name: 'Show chart' }));
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
      expect(screen.getByTestId('volume-histogram')).toBeInTheDocument();
    });

    it('on a phone, closes the notice band for good with its X or Escape', async () => {
      window.matchMedia = vi.fn().mockImplementation((query) => ({
        matches: query.includes('767px'),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }));
      const { unmount } = renderStream();
      fireEvent.click(within(await screen.findByTestId('histogram-callout')).getByRole('button', { name: 'Dismiss new chart notice' }));
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
      unmount();
      const again = renderStream();
      await waitFor(() => expect(screen.getByRole('button', { name: 'Show the log volume chart' })).toBeInTheDocument());
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
      again.unmount();

      window.localStorage.clear();
      renderStream();
      expect(await screen.findByTestId('histogram-callout')).toBeInTheDocument();
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
    });

    it('puts the notice right after the chart button in the Tab order', async () => {
      renderStream();
      const notice = await screen.findByTestId('histogram-callout');
      const chartButton = screen.getByRole('button', { name: 'Show the log volume chart' });
      const buttons = screen.getAllByRole('button');
      const at = buttons.indexOf(chartButton);
      expect(buttons[at + 1]).toBe(within(notice).getByRole('button', { name: 'Show chart' }));
      expect(buttons[at + 2]).toBe(within(notice).getByRole('button', { name: 'Dismiss new chart notice' }));
    });

    it.each([
      ['desktop', 'Show chart'],
      ['desktop', 'Dismiss new chart notice'],
      ['desktop', 'Escape'],
      ['phone', 'Show chart'],
      ['phone', 'Dismiss new chart notice'],
      ['phone', 'Escape'],
    ])('on %s, moves focus to the chart button when the notice closes from inside it (%s)', async (device, how) => {
      window.matchMedia = vi.fn().mockImplementation((query) => ({
        matches: device === 'phone' && query.includes('767px'),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }));
      vi.spyOn(logsApi, 'fetchLogHistogram').mockResolvedValue({
        range_from: '2026-03-28T11:00:00+00:00',
        range_to: '2026-03-28T12:00:00+00:00',
        min_bucket_seconds: null, counted_from: null, counted_to: null, uncounted_days: null,
        bucket_seconds: 1800,
        buckets: [],
      });
      renderStream();
      const notice = await screen.findByTestId('histogram-callout');
      const inside = within(notice).getByRole('button', { name: how === 'Escape' ? 'Show chart' : how });
      act(() => inside.focus());
      if (how === 'Escape') fireEvent.keyDown(inside, { key: 'Escape' });
      else fireEvent.click(inside);
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
      if (how === 'Show chart') expect(await screen.findByTestId('volume-histogram')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /^(Show|Hide) the log volume chart$/ })).toHaveFocus();
    });

    it('leaves focus where it is when Escape closes the notice from elsewhere', async () => {
      renderStream();
      await screen.findByTestId('histogram-callout');
      const list = screen.getByRole('listbox', { name: 'Log list' });
      act(() => list.focus());
      fireEvent.keyDown(list, { key: 'Escape' });
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
      expect(list).toHaveFocus();
    });

    it('dismisses the callout on Escape when no dialog is open', async () => {
      renderStream();
      expect(await screen.findByTestId('histogram-callout')).toBeInTheDocument();
      fireEvent.keyDown(document, { key: 'Escape' });
      expect(screen.queryByTestId('histogram-callout')).not.toBeInTheDocument();
    });
  });
});

// The live stream, its connection, history pages and alert-link focus.
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { LiveLogStream, SSE_HIDDEN_PAUSE_MS, STREAM_SILENCE_RECONNECT_MS } from '../components/logs/LiveLogStream.tsx';
import { parseFocusLogIdFromUrl } from '../utils/filters.ts';
import * as savedViewsApi from '../api/savedViews.ts';
import * as settingsApi from '../api/settings.ts';
import * as logsApi from '../api/logs.ts';
import * as aliasesApi from '../api/aliases.ts';
import * as dockerHostsApi from '../api/dockerHosts.ts';
import * as authApi from '../api/auth.ts';
import { LogEntry } from '../types.ts';
import { AliasContext } from '../context/AliasContext.tsx';
import { chooseOption, toolbarSelect } from './selectDropdownHelpers.ts';
import { announceNearLimit } from '../utils/nearLimit.ts';
import { SKIPPED_NOTE_MS } from '../components/logs/useSkippedNote.ts';
import { MockEventSource, virtualizerControl, sampleLogs, renderWithContext, setupConsoleMocks } from './liveLogStreamSetup.tsx';
import { makeLogFacetsResponse, makeLogListResult, makeSystemSettings, makeAuthStatus } from './apiFixtures.ts';
import { getByTooltip } from './tooltipQueries.ts';

vi.mock('@tanstack/react-virtual', async () => (await import('./liveLogStreamVirtualizer.ts')).virtualizerMock);

describe('Console live stream and history pages', () => {
  setupConsoleMocks();

  it('maintains top-to-bottom stream direction and prepends SSE logs to the top', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Verify initial order is DESC (newest log id 101 appears before id 104)
    const logRows = document.querySelectorAll('.log-row');
    expect(logRows.length).toBe(4);
    expect(logRows[0]).toHaveTextContent('Nginx upstream connection timeout');
    expect(logRows[3]).toHaveTextContent('Container started cleanly');

    // Simulate new SSE event arrival
    const newEntry: LogEntry = {
      id: 105,
      timestamp: '2026-09-03T14:35:00.000Z',
      received_at: '2026-09-03T14:35:00.010Z',
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'kernel',
      facility: 0,
      severity: 2,
      message: 'Hardware error corrected by ECC',
      raw: '<10>1 2026-09-03T14:35:00.000Z homelab-host kernel - - - Hardware error corrected by ECC',
    };

    expect(MockEventSource.instances.length).toBeGreaterThan(0);
    const es = MockEventSource.instances[0];
    act(() => {
      es.emit('log', newEntry);
    });

    // Newest log should be prepended to the top (index 0)
    await waitFor(() => {
      const updatedRows = document.querySelectorAll('.log-row');
      expect(updatedRows[0]).toHaveTextContent('Hardware error corrected by ECC');
    });
  });

  it('shows the high-load note while the stream skips entries, adding them up, and clears it after the last skip', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
      await waitFor(() => {
        expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
      });
      expect(screen.queryByTestId('stream-load-note')).not.toBeInTheDocument();

      const es = MockEventSource.instances[MockEventSource.instances.length - 1];
      act(() => {
        es.emit('skipped', { count: 1200 });
      });
      expect(screen.getByTestId('stream-load-note')).toHaveTextContent(
        'High load: 1,200 live updates skipped. Every log is still stored; search to see them.',
      );

      await act(async () => {
        await vi.advanceTimersByTimeAsync(SKIPPED_NOTE_MS - 1000);
      });
      act(() => {
        es.emit('skipped', { count: 34 });
      });
      expect(screen.getByTestId('stream-load-note')).toHaveTextContent('1,234 live updates skipped');

      // Ten seconds after the last skip, not the first
      await act(async () => {
        await vi.advanceTimersByTimeAsync(SKIPPED_NOTE_MS - 1000);
      });
      expect(screen.getByTestId('stream-load-note')).toBeInTheDocument();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(screen.queryByTestId('stream-load-note')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('says LogShed is busy while the event loop is near its limit, and not for a full queue alone', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });
    try {
      act(() => announceNearLimit('queue'));
      expect(screen.queryByTestId('stream-load-note')).not.toBeInTheDocument();
      act(() => announceNearLimit('loop'));
      expect(screen.getByTestId('stream-load-note')).toHaveTextContent('LogShed is busy: live updates may arrive late.');

      // A skip count says more, so it takes the note's place
      const es = MockEventSource.instances[MockEventSource.instances.length - 1];
      act(() => {
        es.emit('skipped', { count: 1 });
      });
      expect(screen.getByTestId('stream-load-note')).toHaveTextContent('High load: 1 live update skipped.');

      act(() => announceNearLimit(null));
      expect(screen.getByTestId('stream-load-note')).toHaveTextContent('High load: 1 live update skipped.');
    } finally {
      act(() => announceNearLimit(null));
    }
  });

  it('displays auto-scroll pause banner and jumps to top on click', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Pause auto-scroll by clicking the auto-scroll toggle button
    const autoScrollBtn = screen.getByText('Auto-Scroll ON');
    fireEvent.click(autoScrollBtn);

    expect(screen.getByText('Paused')).toBeInTheDocument();

    // Emit a new log event while paused
    const newEntry: LogEntry = {
      id: 106,
      timestamp: '2026-09-03T14:40:00.000Z',
      received_at: '2026-09-03T14:40:00.010Z',
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'test',
      facility: 1,
      severity: 6,
      message: 'New incoming background log',
      raw: '<14>1 2026-09-03T14:40:00.000Z homelab-host test - - - New incoming background log',
    };

    const es = MockEventSource.instances[0];
    act(() => {
      es.emit('log', newEntry);
    });

    // Floating banner should appear with "Auto-scroll paused (1 new log at top)" and "Click to jump to top"
    await waitFor(() => {
      expect(screen.getByText(/Auto-scroll paused \(1 new log at top\)/i)).toBeInTheDocument();
      expect(screen.getByText(/Click to jump to top/i)).toBeInTheDocument();
    });

    // Click floating banner to jump to top and resume
    const jumpBtn = screen.getByText(/Click to jump to top/i);
    fireEvent.click(jumpBtn);

    await waitFor(() => {
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
      expect(screen.queryByText(/Auto-scroll paused/i)).toBeNull();
    });
  });

  it('anchors scroll position when incoming logs arrive while auto-scroll is paused so visible logs do not move down', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Locate the scroll container
    const scrollContainer = document.querySelector('.overflow-y-auto') as HTMLElement;
    expect(scrollContainer).toBeInTheDocument();

    // Simulate scrolling down 200px (user looking at older logs)
    let scrollTopValue = 200;
    Object.defineProperty(scrollContainer, 'scrollTop', {
      get: () => scrollTopValue,
      set: (val: number) => { scrollTopValue = val; },
      configurable: true,
    });
    fireEvent.scroll(scrollContainer, { target: { scrollTop: 200 } });

    // Auto-scroll is now paused
    expect(screen.getByText('Paused')).toBeInTheDocument();

    // Emit 3 new incoming SSE logs
    const es = MockEventSource.instances[0];
    const newLogs: LogEntry[] = Array.from({ length: 3 }, (_, i) => ({
      id: 500 + i,
      timestamp: `2026-09-03T16:00:0${i}.000Z`,
      received_at: `2026-09-03T16:00:0${i}.010Z`,
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'test',
      facility: 1,
      severity: 6,
      message: `Anchored incoming log #${i}`,
      raw: `raw`,
    }));

    act(() => {
      newLogs.forEach((l) => es.emit('log', l));
    });

    // Wait for the floating paused banner (3 new logs at top)
    await waitFor(() => {
      expect(screen.getByText(/Auto-scroll paused \(3 new logs at top\)/i)).toBeInTheDocument();
    });

    // Once scrolling has stopped, scrollTop is compensated by 3 * 28 = 84px to prevent content jumping (200 + 84 = 284px)
    await waitFor(() => expect(scrollContainer.scrollTop).toBe(284));
  });

  it('automatically fetches older logs with offset pagination on infinite scroll', async () => {
    // Render only a viewport's worth of rows at each end, as the real virtualizer does
    virtualizerControl.edgeRows = 20;
    // Generate 500 initial logs
    const batch1: LogEntry[] = Array.from({ length: 500 }, (_, i) => ({
      id: 1000 - i,
      timestamp: new Date(Date.now() - i * 1000).toISOString(),
      received_at: new Date(Date.now() - i * 1000).toISOString(),
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'nginx',
      facility: 1,
      severity: 3,
      message: `Batch 1 Log item #${1000 - i}`,
      raw: `Log ${1000 - i}`,
    }));

    const batch2: LogEntry[] = Array.from({ length: 250 }, (_, i) => ({
      id: 500 - i,
      timestamp: new Date(Date.now() - (500 + i) * 1000).toISOString(),
      received_at: new Date(Date.now() - (500 + i) * 1000).toISOString(),
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'nginx',
      facility: 1,
      severity: 3,
      message: `Batch 2 Log item #${500 - i}`,
      raw: `Log ${500 - i}`,
    }));

    const fetchLogsSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(async (params: any) => {
      if (!params.offset || params.offset === 0) {
        return makeLogListResult({ logs: batch1, total: 750, limit: 500, offset: 0 });
      }
      return makeLogListResult({ logs: batch2, total: 750, limit: 500, offset: 500 });
    });

    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    // Wait for initial batch of 500 logs to load
    await waitFor(() => {
      expect(screen.getByText('Batch 1 Log item #1000')).toBeInTheDocument();
    });

    // Virtualizer and scroll observer trigger loadMoreLogs for batch 2
    await waitFor(() => {
      expect(screen.getByText('Batch 2 Log item #251')).toBeInTheDocument();
    });

    // Total of 750 logs loaded, and end-of-history banner appears
    await waitFor(() => {
      expect(screen.getByText(/Reached the end of loaded history \(750 logs loaded\)/i)).toBeInTheDocument();
    });

    // Verify fetchLogs was called with offset 0 and then offset 500
    expect(fetchLogsSpy).toHaveBeenCalledWith(expect.objectContaining({ offset: 0, limit: 500 }), expect.anything());
    expect(fetchLogsSpy).toHaveBeenCalledWith(expect.objectContaining({ offset: 500, limit: 500 }), expect.anything());
  });

  it('pauses live SSE stream and displays indicator when a historical time ceiling (To) is set', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Initially with no 'to' filter, Auto-Scroll ON button is shown
    expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
    expect(screen.queryByText(/Historical Range \(Stream Paused\)/i)).toBeNull();

    // Select Custom time preset to reveal From and To inputs
    chooseOption(toolbarSelect('Time'), 'Custom...');

    // Enter a past date into the "To:" input
    const datetimeInputs = document.querySelectorAll('input[type="datetime-local"]');
    const toInput = datetimeInputs[1] as HTMLInputElement;
    fireEvent.change(toInput, { target: { value: '2026-09-01T12:00' } });

    // The toolbar now displays the Historical Range (Stream Paused) badge instead of Auto-Scroll
    await waitFor(() => {
      expect(screen.getByText(/Historical Range \(Stream Paused\)/i)).toBeInTheDocument();
      expect(screen.queryByText('Auto-Scroll ON')).toBeNull();
    });
  });

  it('filters incoming SSE logs client-side when an active search query is applied', async () => {
    // Start with search filter applied
    vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
      logs: [sampleLogs[0]], // only the nginx timeout log initially
      total: 1,
      limit: 500,
      offset: 0,
    }));

    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Enter a search query in the search bar
    const searchInput = screen.getByPlaceholderText(/Search logs/i);
    fireEvent.change(searchInput, { target: { value: 'timeout' } });
    fireEvent.keyDown(searchInput, { key: 'Enter', code: 'Enter' });

    await waitFor(() => {
      expect(searchInput).toHaveValue('timeout');
    });

    expect(MockEventSource.instances.length).toBeGreaterThan(0);
    const es = MockEventSource.instances[0];

    // 1. Emit an unrelated SSE log event (does not match 'timeout')
    const unrelatedLog: LogEntry = {
      id: 201,
      timestamp: '2026-09-03T14:50:00.000Z',
      received_at: '2026-09-03T14:50:00.010Z',
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'cron',
      facility: 9,
      severity: 6,
      message: 'Clean routine backup completed',
      raw: '<14>1 2026-09-03T14:50:00.000Z homelab-host cron - - - Clean routine backup completed',
    };

    act(() => {
      es.emit('log', unrelatedLog);
    });

    // 2. Emit a matching SSE log event (matches 'timeout')
    const matchingLog: LogEntry = {
      id: 202,
      timestamp: '2026-09-03T14:50:05.000Z',
      received_at: '2026-09-03T14:50:05.010Z',
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'nginx',
      facility: 1,
      severity: 3,
      message: 'Gateway timeout 504 on backend upstream',
      raw: '<11>1 2026-09-03T14:50:05.000Z homelab-host nginx - - - Gateway timeout 504 on backend upstream',
    };

    act(() => {
      es.emit('log', matchingLog);
    });

    // Matching log appears in stream
    await waitFor(() => {
      expect(screen.getByText('Gateway timeout 504 on backend upstream')).toBeInTheDocument();
    });

    // Unrelated non-matching log was dropped and NEVER appears in the DOM
    expect(screen.queryByText('Clean routine backup completed')).toBeNull();
  });

  it('batches rapid SSE event bursts into state updates and accumulates facets incrementally', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    const es = MockEventSource.instances[0];

    // Emit 20 rapid SSE logs in a tight loop
    const rapidLogs: LogEntry[] = Array.from({ length: 20 }, (_, i) => ({
      id: 300 + i,
      timestamp: `2026-09-03T15:00:${String(i).padStart(2, '0')}.000Z`,
      received_at: `2026-09-03T15:00:${String(i).padStart(2, '0')}.010Z`,
      source_ip: '192.168.1.75',
      source_alias: 'storage-node',
      app_name: i === 19 ? 'zfs-scrub' : 'samba',
      facility: 1,
      severity: 6,
      message: `Rapid throughput event #${i}`,
      raw: `<14>1 2026-09-03T15:00:00.000Z storage-node samba - - - Rapid throughput event #${i}`,
    }));

    act(() => {
      rapidLogs.forEach((log) => es.emit('log', log));
    });

    // Verify newest log (index 19) is rendered at the top
    await waitFor(() => {
      expect(screen.getByText('Rapid throughput event #19')).toBeInTheDocument();
    });

    // Verify all 20 events are present in the list (total 4 original + 20 = 24 rows)
    const rows = document.querySelectorAll('.log-row');
    expect(rows.length).toBe(24);
    expect(rows[0]).toHaveTextContent('Rapid throughput event #19');
    expect(rows[19]).toHaveTextContent('Rapid throughput event #0');

    // Verify newly introduced source and app were incrementally accumulated
    expect(screen.getByRole('button', { name: 'storage-node' })).toBeInTheDocument();
  });

  it('displays "1,000+ logs" when total_capped is true instead of a literal 1,001', async () => {
    vi.spyOn(logsApi, 'fetchLogs').mockResolvedValueOnce({
      logs: [...sampleLogs],
      total: 1001,
      total_capped: true,
      limit: 500,
      offset: 0,
      query_fallback_reason: null,
      next_before_ts: null,
      next_before_id: null,
      pattern_scanned: null,
    });

    window.history.replaceState({}, '', '?q=timeout');

    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Check that capped representation appears and literal 1,001 does not
    const cappedIndicators = screen.getAllByText('1,000+ logs');
    expect(cappedIndicators.length).toBeGreaterThan(0);
    expect(screen.queryByText('1,001')).toBeNull();
    expect(screen.queryByText('1,001 logs')).toBeNull();

    window.history.replaceState({}, '', '/');
  });
});

describe('LiveLogStream loading, connection and selection', () => {
  const renderStream = () =>
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: vi.fn() }}>
        <LiveLogStream onDiagnoseAi={vi.fn()} />
      </AliasContext.Provider>
    );

  beforeEach(() => {
    window.history.replaceState(null, '', '/');
    vi.restoreAllMocks();
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
    MockEventSource.instances = [];
    virtualizerControl.edgeRows = null;
    virtualizerControl.headOnly = false;
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as any;
    vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
      logs: [...sampleLogs],
      total: sampleLogs.length,
      limit: 500,
      offset: 0,
    }));
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({
      sources: ['homelab-host', 'opnsense-router'],
      apps: ['nginx'],
      host_to_apps: {},
      app_to_hosts: {},
    }));
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([]);
  });

  it('Filter button loads logs with the current filters', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    renderStream();
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
    chooseOption(toolbarSelect('Severity'), 'Error (3) and more severe');
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(expect.objectContaining({ severity_max: 3 }), expect.anything());
    });
    fetchSpy.mockClear();
    fireEvent.click(screen.getByLabelText('Search now'));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    const arg = fetchSpy.mock.calls[0][0] as any;
    expect(arg.severity_max).toBe(3);
    expect(arg.limit).toBe(500);
  });

  it('shows the error message when loading logs fails', async () => {
    vi.spyOn(logsApi, 'fetchLogs').mockRejectedValue(new Error('fts5: syntax error near "("'));
    renderStream();
    expect(await screen.findByText('fts5: syntax error near "("')).toBeInTheDocument();
  });

  it('shows a disconnected pill and retries when the live stream closes', async () => {
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    const es = MockEventSource.instances[0] as any;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      es.readyState = 2;
      act(() => {
        es.onerror?.(new Event('error'));
      });
      expect(screen.getByText('Live stream disconnected')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Reconnect' })).toBeInTheDocument();
      vi.spyOn(authApi, 'getAuthStatus').mockResolvedValue(makeAuthStatus({ authenticated: true }));
      const before = MockEventSource.instances.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2100);
      });
      expect(MockEventSource.instances.length).toBeGreaterThan(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it('dispatches logshed:unauthorized when the stream closes and the session is gone', async () => {
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    const es = MockEventSource.instances[0] as any;
    const handler = vi.fn();
    window.addEventListener('logshed:unauthorized', handler);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.spyOn(authApi, 'getAuthStatus').mockResolvedValue(makeAuthStatus({ authenticated: false }));
      es.readyState = 2;
      act(() => {
        es.onerror?.(new Event('error'));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2100);
      });
      expect(handler).toHaveBeenCalled();
    } finally {
      window.removeEventListener('logshed:unauthorized', handler);
      vi.useRealTimers();
    }
  });

  it('closes the live stream immediately on pagehide and reconnects on bfcache pageshow', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    const es = MockEventSource.instances[0];
    const closeSpy = vi.spyOn(es, 'close');
    const fetchesBefore = fetchSpy.mock.calls.length;
    expect(closeSpy).not.toHaveBeenCalled();
    act(() => {
      window.dispatchEvent(new Event('pagehide'));
    });
    expect(closeSpy).toHaveBeenCalled();

    // Returning from bfcache (persisted=true) reconnects SSE and refreshes the top rows
    const countBeforeShow = MockEventSource.instances.length;
    const pageshow = new Event('pageshow') as PageTransitionEvent;
    Object.defineProperty(pageshow, 'persisted', { value: true });
    act(() => {
      window.dispatchEvent(pageshow);
    });
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(countBeforeShow));
    expect(fetchSpy.mock.calls.length).toBeGreaterThan(fetchesBefore);
  });

  it('pauses the live stream after 30s in a hidden tab, then reconnects and refreshes on return', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    const firstEs = MockEventSource.instances[0];
    const closeSpy = vi.spyOn(firstEs, 'close');
    const initialFetches = fetchSpy.mock.calls.length;

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      // Still open during the grace period
      await act(async () => {
        await vi.advanceTimersByTimeAsync(SSE_HIDDEN_PAUSE_MS - 1000);
      });
      expect(closeSpy).not.toHaveBeenCalled();

      // Closed once the hidden grace period elapses, without showing a disconnect banner
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1500);
      });
      expect(closeSpy).toHaveBeenCalled();
      expect(screen.queryByText('Live stream disconnected')).not.toBeInTheDocument();

      // Returning to the tab reconnects the stream and refreshes the top of the list
      const countBeforeReturn = MockEventSource.instances.length;
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      // After the missed logs are fetched
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(countBeforeReturn));
      expect(fetchSpy.mock.calls.length).toBeGreaterThan(initialFetches);
    } finally {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      vi.useRealTimers();
    }
  });

  // These turn fake timers on before the stream starts, so its silence check runs on them
  it('reconnects a stream that has sent nothing for 40s while visible, after fetching the logs it missed', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderStream();
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
      await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
      const firstEs = MockEventSource.instances[0];
      const closeSpy = vi.spyOn(firstEs, 'close');
      const initialFetches = fetchSpy.mock.calls.length;

      await act(async () => {
        await vi.advanceTimersByTimeAsync(STREAM_SILENCE_RECONNECT_MS - 6000);
      });
      expect(closeSpy).not.toHaveBeenCalled();
      expect(MockEventSource.instances.length).toBe(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(closeSpy).toHaveBeenCalled();
      await waitFor(() => expect(MockEventSource.instances.length).toBe(2));
      expect(fetchSpy.mock.calls.length).toBeGreaterThan(initialFetches);
      expect(screen.queryByText('Live stream disconnected')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a quiet stream open while the server pings it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderStream();
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
      const es = MockEventSource.instances[0];
      const closeSpy = vi.spyOn(es, 'close');

      for (let i = 0; i < 8; i++) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(15_000);
        });
        act(() => es.emit('ping', ''));
      }
      expect(closeSpy).not.toHaveBeenCalled();
      expect(MockEventSource.instances.length).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps a stream open while logs arrive, without pings', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderStream();
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
      const es = MockEventSource.instances[0];
      const closeSpy = vi.spyOn(es, 'close');

      for (let i = 0; i < 8; i++) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(15_000);
        });
        act(() => es.emit('log', { ...sampleLogs[0], id: 9000 + i }));
      }
      expect(closeSpy).not.toHaveBeenCalled();
      expect(MockEventSource.instances.length).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('leaves a stream the browser is already reconnecting to the browser', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderStream();
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
      const es = MockEventSource.instances[0];
      const closeSpy = vi.spyOn(es, 'close');
      es.readyState = 0;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(STREAM_SILENCE_RECONNECT_MS + 20_000);
      });
      expect(closeSpy).not.toHaveBeenCalled();
      expect(MockEventSource.instances.length).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('still reconnects a silent stream when fetching the missed logs fails', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderStream();
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
      await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
      fetchSpy.mockRejectedValue(new TypeError('Load failed'));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(STREAM_SILENCE_RECONNECT_MS + 5000);
      });
      await waitFor(() => expect(MockEventSource.instances.length).toBe(2));
    } finally {
      vi.useRealTimers();
    }
  });

  it('leaves a silent stream in a hidden tab to the hidden-tab pause', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderStream();
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
      const closeSpy = vi.spyOn(MockEventSource.instances[0], 'close');
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      // No visibilitychange event, so the hidden pause is not armed and only the silence check could act
      await act(async () => {
        await vi.advanceTimersByTimeAsync(STREAM_SILENCE_RECONNECT_MS + 20_000);
      });
      expect(closeSpy).not.toHaveBeenCalled();
      expect(MockEventSource.instances.length).toBe(1);
    } finally {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      vi.useRealTimers();
    }
  });

  it('resumes the stream when a frozen tab fires its pause and becomes visible before React renders', async () => {
    // iOS freezes a locked page's timers; on unlock the overdue pause can run while the page still
    // counts as hidden, and the page turns visible before React renders the pause
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    const firstEs = MockEventSource.instances[0];
    const closeSpy = vi.spyOn(firstEs, 'close');

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      const countBeforeUnlock = MockEventSource.instances.length;
      const fetchesBeforeUnlock = fetchSpy.mock.calls.length;
      // The overdue timer and the visibility change in one turn, with no render between them
      act(() => {
        vi.advanceTimersByTime(SSE_HIDDEN_PAUSE_MS);
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
      });
      expect(closeSpy).toHaveBeenCalled();
      // The missed logs are fetched, then a new stream opens
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(countBeforeUnlock));
      expect(fetchSpy.mock.calls.length).toBeGreaterThan(fetchesBeforeUnlock);
      // Resumed once, not twice
      expect(MockEventSource.instances.length).toBe(countBeforeUnlock + 1);
    } finally {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      vi.useRealTimers();
    }
  });

  it('does not reopen the live stream in a hidden tab when an earlier catch-up finishes late', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      // First pause while hidden
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
        vi.advanceTimersByTime(SSE_HIDDEN_PAUSE_MS);
      });
      const countAfterPause = MockEventSource.instances.length;

      // Return with a hanging fetchLogs
      let resolveHanging!: (val: any) => void;
      fetchSpy.mockImplementationOnce(
        () => new Promise((resolve) => {
          resolveHanging = resolve;
        }),
      );
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });

      // Hide again past the pause before the catch-up answers
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
        vi.advanceTimersByTime(SSE_HIDDEN_PAUSE_MS);
      });

      // Now release the stale catch-up while the tab is still hidden
      await act(async () => {
        resolveHanging({
          logs: [...sampleLogs],
          total: sampleLogs.length,
          limit: 500,
          offset: 0,
          total_capped: false,
          query_fallback_reason: null,
        });
        await Promise.resolve();
        await Promise.resolve();
      });

      // Must NOT reopen EventSource while the tab is hidden
      expect(MockEventSource.instances.length).toBe(countAfterPause);

      // Showing the tab again runs a fresh catch-up and reopens the stream
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await waitFor(() => expect(MockEventSource.instances.length).toBe(countAfterPause + 1));
    } finally {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      vi.useRealTimers();
    }
  });

  it('reopens the live stream after a brief hide during a bfcache pageshow catch-up', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogs');
    renderStream();
    await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(0));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      // Simulate pagehide closing the stream
      act(() => {
        window.dispatchEvent(new Event('pagehide'));
      });
      const countAfterHide = MockEventSource.instances.length;

      // bfcache pageshow starts a catch-up that hangs briefly
      let resolveCatchUp!: (val: any) => void;
      fetchSpy.mockImplementationOnce(
        () => new Promise((resolve) => {
          resolveCatchUp = resolve;
        }),
      );
      const pageshow = new Event('pageshow') as PageTransitionEvent;
      Object.defineProperty(pageshow, 'persisted', { value: true });
      act(() => {
        window.dispatchEvent(pageshow);
      });

      // Tab hides briefly (< 30s) before the catch-up resolves
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });

      await act(async () => {
        resolveCatchUp({
          logs: [...sampleLogs],
          total: sampleLogs.length,
          limit: 500,
          offset: 0,
          total_capped: false,
          query_fallback_reason: null,
        });
        await Promise.resolve();
        await Promise.resolve();
      });

      // Still closed while hidden
      expect(MockEventSource.instances.length).toBe(countAfterHide);

      // Returning visible before 30s must resume instead of staying wedged closed
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await waitFor(() => expect(MockEventSource.instances.length).toBe(countAfterHide + 1));
    } finally {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      vi.useRealTimers();
    }
  });

  it('resets the shift-click anchor after deleting a log from the detail modal', async () => {
    vi.spyOn(logsApi, 'deleteSingleLog').mockResolvedValue(undefined as any);
    renderStream();
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
    // Anchor the range at row index 2 (id 103)
    fireEvent.click(document.querySelectorAll('.log-row')[2].firstElementChild as HTMLElement);
    expect(screen.getByText('1 log selected')).toBeInTheDocument();
    // Open log 101 (row 0) and delete it from the detail modal
    fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
    await screen.findByText(/Log Record #101/i);
    fireEvent.click(getByTooltip(document.body, 'Delete this log record permanently'));
    fireEvent.click(screen.getByText('Confirm Delete'));
    await waitFor(() => expect(document.querySelectorAll('.log-row').length).toBe(3));
    // Shift-click row 0 (id 102): with a stale anchor this would select a whole range of 3
    fireEvent.click(document.querySelectorAll('.log-row')[0].firstElementChild as HTMLElement, { shiftKey: true });
    expect(screen.getByText('2 logs selected')).toBeInTheDocument();
  });
});

describe('Focus on the log an alert link points at', () => {
  const range = 'time=2026-09-03T14:29:00.000Z&to=2026-09-03T14:31:00.000Z';

  const renderStream = () =>
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: vi.fn() }}>
        <LiveLogStream onDiagnoseAi={vi.fn()} />
      </AliasContext.Provider>
    );

  const focusedRows = () => Array.from(document.querySelectorAll('.log-row[data-focused="true"]'));

  beforeEach(() => {
    vi.restoreAllMocks();
    MockEventSource.instances = [];
    virtualizerControl.edgeRows = null;
    virtualizerControl.headOnly = false;
    virtualizerControl.scrollToIndex = vi.fn();
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({}));
    vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: [...sampleLogs], total: sampleLogs.length, limit: 500, offset: 0 }));
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({
      sources: ['homelab-host', 'opnsense-router'],
      apps: ['nginx'],
      host_to_apps: {},
      app_to_hosts: {},
    }));
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([]);
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
    vi.spyOn(savedViewsApi, 'fetchSavedViews').mockResolvedValue([]);
  });

  afterEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('reads only a positive whole number from the focus parameter', () => {
    for (const [query, expected] of [
      ['?focus=103', 103],
      ['?focus=0', null],
      ['?focus=-3', null],
      ['?focus=abc', null],
      ['?focus=12.5', null],
      ['', null],
    ] as const) {
      window.history.replaceState(null, '', `/${query}`);
      expect(parseFocusLogIdFromUrl()).toBe(expected);
    }
  });

  it('scrolls to and highlights the focused log, and does not send focus as a filter', async () => {
    window.history.replaceState(null, '', `/?${range}&focus=${sampleLogs[2].id}`);
    renderStream();

    // The row is highlighted when it renders; the scroll follows in an effect, which a slow runner can run later
    await waitFor(() => {
      expect(focusedRows()).toHaveLength(1);
      expect(virtualizerControl.scrollToIndex).toHaveBeenCalledWith(2, { align: 'center' });
    });
    expect(focusedRows()[0]).toHaveTextContent(sampleLogs[2].message);
    const params = vi.mocked(logsApi.fetchLogs).mock.calls[0][0] as Record<string, unknown>;
    expect(params).not.toHaveProperty('focus');
    // The link's range is kept as filters, with the focus parameter beside them
    expect(window.location.search).toContain(`focus=${sampleLogs[2].id}`);
  });

  it('loads older pages until the focused log is found', async () => {
    const newerPage: LogEntry[] = Array.from({ length: 500 }, (_, i) => ({
      ...sampleLogs[0],
      id: 5000 - i,
      message: `later line ${i}`,
    }));
    const trigger: LogEntry = { ...sampleLogs[1], id: 4321, message: 'the line that fired the alert' };
    vi.mocked(logsApi.fetchLogs).mockImplementation(async (params: any) =>
      params.offset === 0
        ? makeLogListResult({ logs: newerPage, total: 501, limit: 500, offset: 0 })
        : makeLogListResult({ logs: [trigger], total: 501, limit: 500, offset: 500 })
    );
    virtualizerControl.edgeRows = 3;
    window.history.replaceState(null, '', `/?${range}&focus=4321`);
    renderStream();

    await waitFor(() => {
      expect(focusedRows()).toHaveLength(1);
      expect(virtualizerControl.scrollToIndex).toHaveBeenCalledWith(500, { align: 'center' });
    });
    expect(focusedRows()[0]).toHaveTextContent('the line that fired the alert');
    expect(vi.mocked(logsApi.fetchLogs).mock.calls.map((c) => (c[0] as any).offset)).toEqual([0, 500]);
  });

  it('stops highlighting and drops the focus parameter when the filters change', async () => {
    window.history.replaceState(null, '', `/?${range}&focus=${sampleLogs[0].id}`);
    renderStream();
    await waitFor(() => expect(focusedRows()).toHaveLength(1));

    const hostChip = await waitFor(() => {
      const chip = screen.getAllByTestId('quick-filter-host').find((el) => el.textContent === 'homelab-host');
      expect(chip).toBeTruthy();
      return chip as HTMLElement;
    });
    fireEvent.click(hostChip);

    await waitFor(() => expect(focusedRows()).toHaveLength(0));
    expect(window.location.search).not.toContain('focus=');
  });
});

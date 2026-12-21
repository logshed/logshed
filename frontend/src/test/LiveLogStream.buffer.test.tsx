// The buffer cap, live rows while scrolled back or scrolling, and row keys.
import { screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { MOBILE_LOG_ROW_HEIGHT, DESKTOP_LOG_ROW_HEIGHT } from '../components/logs/LogRow.tsx';
import * as logsApi from '../api/logs.ts';
import { SSE_HIDDEN_PAUSE_MS } from '../components/logs/LiveLogStream.tsx';
import { LogEntry } from '../types.ts';
import { MockEventSource, virtualizerControl, sampleLogs, setupStreamMocks } from './liveLogStreamSetup.tsx';
import { makeLogListResult } from './apiFixtures.ts';
import { getByTooltip } from './tooltipQueries.ts';

vi.mock('@tanstack/react-virtual', async () => (await import('./liveLogStreamVirtualizer.ts')).virtualizerMock);

// A phone: the narrow layout and a coarse (touch) pointer
const useTouchScreen = () => {
  window.matchMedia = ((query: string) => ({
    matches: query.includes('max-width') || query.includes('pointer: coarse'),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as any;
};

describe('Console buffer and live rows', () => {
  const { renderStream } = setupStreamMocks();

  describe('buffer cap', () => {
    const makeLog = (id: number, label: string): LogEntry => ({
      id,
      timestamp: new Date(Date.UTC(2026, 8, 3, 12, 0, 0) + id).toISOString(),
      received_at: new Date(Date.UTC(2026, 8, 3, 12, 0, 0) + id).toISOString(),
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'nginx',
      facility: 1,
      severity: 6,
      message: `${label} ${id}`,
      raw: 'raw',
    });

    // History pages: offset N returns the rows ranked N..N+499 in a 100,000-row result set (newest first)
    const mockHistory = () =>
      vi.spyOn(logsApi, 'fetchLogs').mockImplementation(async (params: any) => {
        const offset = params.offset ?? 0;
        return makeLogListResult({
          logs: Array.from({ length: 500 }, (_, i) => makeLog(100000 - offset - i, 'History')),
          total: 100000,
          limit: 500,
          offset,
        });
      });

    const setupScroller = () => {
      const scroller = document.querySelector('.overflow-y-auto') as HTMLElement;
      let top = 0;
      Object.defineProperty(scroller, 'scrollTop', { get: () => top, set: (v: number) => { top = v; }, configurable: true });
      Object.defineProperty(scroller, 'scrollHeight', { get: () => 10000, configurable: true });
      Object.defineProperty(scroller, 'clientHeight', { get: () => 500, configurable: true });
      return {
        // Near the bottom: pauses auto-scroll and loads the next page
        toBottom: () => { top = 9400; fireEvent.scroll(scroller); },
        toTop: () => { top = 0; fireEvent.scroll(scroller); },
      };
    };

    const bufferCount = () =>
      Number(screen.getByText(/Screen Buffer:/).textContent!.replace(/[^0-9]/g, ''));

    const loadPages = async (fetchSpy: ReturnType<typeof mockHistory>, scroller: ReturnType<typeof setupScroller>, pages: number) => {
      for (let p = 1; p < pages; p++) {
        scroller.toBottom();
        await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith(expect.objectContaining({ offset: p * 500 }), expect.anything()));
        await waitFor(() => expect(bufferCount()).toBe((p + 1) * 500));
      }
    };

    const emitLive = (count: number) => {
      const es = MockEventSource.instances[MockEventSource.instances.length - 1];
      act(() => {
        for (let i = 0; i < count; i++) es.emit('log', makeLog(200000 + i, 'Live'));
      });
    };

    it('keeps the newest 3,000 rows while auto-scroll is on and pages on without a gap', async () => {
      virtualizerControl.edgeRows = 20;
      virtualizerControl.headOnly = true;
      const fetchSpy = mockHistory();
      renderStream();
      await waitFor(() => expect(bufferCount()).toBe(500));
      const scroller = setupScroller();
      await loadPages(fetchSpy, scroller, 5);

      scroller.toTop();
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
      emitLive(600);
      // The last 100 rows flush on the 100 ms batch timer; the newest row shows at the top
      await waitFor(() => expect(screen.getByText('Live 200599')).toBeInTheDocument());
      await waitFor(() => expect(bufferCount()).toBe(3000));

      // 100 of the 2,500 history rows were trimmed, so the next page starts at offset 2,400
      fetchSpy.mockClear();
      scroller.toBottom();
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
      expect(fetchSpy).toHaveBeenCalledWith(expect.objectContaining({ offset: 2400 }), expect.anything());
    });

    it('pages a pattern view on from the last row kept after the list is trimmed', async () => {
      virtualizerControl.edgeRows = 20;
      virtualizerControl.headOnly = true;
      window.history.replaceState(null, '', '/?pattern=7');
      try {
        // 4,000 matches with ids 100000 down to 96001, read from a cursor; the last page has no next one
        const fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(async (params: any) => {
          const first = params.before_id !== undefined ? params.before_id - 1 : 100000;
          const rows = Array.from({ length: Math.min(500, first - 96000) }, (_, i) => makeLog(first - i, 'Match'));
          const last = rows[rows.length - 1];
          return makeLogListResult({
            logs: rows,
            total: first - 96000,
            limit: 500,
            next_before_ts: last.id > 96001 ? last.timestamp : null,
            next_before_id: last.id > 96001 ? last.id : null,
          });
        });
        renderStream();
        await waitFor(() => expect(bufferCount()).toBe(500));
        const scroller = setupScroller();
        for (let count = 1000; count <= 4000; count += 500) {
          scroller.toBottom();
          await waitFor(() => expect(bufferCount()).toBe(count));
        }

        // Back at the top the list keeps its newest 3,000 rows: ids 100000 to 97001
        scroller.toTop();
        await waitFor(() => expect(bufferCount()).toBe(3000));
        fetchSpy.mockClear();
        scroller.toBottom();
        await waitFor(() => expect(bufferCount()).toBe(3500));
        expect(fetchSpy).toHaveBeenCalledWith(
          expect.objectContaining({ before_id: 97001, before_ts: makeLog(97001, '').timestamp }),
          expect.anything(),
        );

        // Live rows trim the list too: 600 of them leave 2,400 matches, down to id 97601
        scroller.toTop();
        await waitFor(() => expect(bufferCount()).toBe(3000));
        emitLive(600);
        await waitFor(() => expect(screen.getByText('Live 200599')).toBeInTheDocument());
        await waitFor(() => expect(bufferCount()).toBe(3000));
        fetchSpy.mockClear();
        scroller.toBottom();
        await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith(expect.objectContaining({ before_id: 97601 }), expect.anything()));
      } finally {
        window.history.replaceState(null, '', '/');
      }
    });

    it('drops a history page that answers after the list was trimmed, and asks again from the last row kept', async () => {
      virtualizerControl.edgeRows = 20;
      virtualizerControl.headOnly = true;
      const fetchSpy = mockHistory();
      renderStream();
      await waitFor(() => expect(bufferCount()).toBe(500));
      const scroller = setupScroller();
      await loadPages(fetchSpy, scroller, 7);

      // The page at offset 3,500 is still loading when a return to the top trims the list to 3,000
      let answer!: () => void;
      fetchSpy.mockImplementationOnce((params: any) => new Promise((resolve) => {
        answer = () => resolve(makeLogListResult({
          logs: Array.from({ length: 500 }, (_, i) => makeLog(100000 - params.offset - i, 'History')),
          total: 100000, limit: 500, offset: params.offset,
        }));
      }));
      scroller.toBottom();
      await waitFor(() => expect(fetchSpy).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 3500 }), expect.anything()));
      scroller.toTop();
      await waitFor(() => expect(bufferCount()).toBe(3000));
      scroller.toBottom();
      await act(async () => { answer(); });
      expect(bufferCount()).toBe(3000);
      scroller.toBottom();
      await waitFor(() => expect(fetchSpy).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 3000 }), expect.anything()));
      await waitFor(() => expect(bufferCount()).toBe(3500));
    });

    it('resumes auto-scroll at the top within half a second of the page opening', async () => {
      virtualizerControl.edgeRows = 20;
      virtualizerControl.headOnly = true;
      const fetchSpy = mockHistory();
      renderStream();
      await waitFor(() => expect(bufferCount()).toBe(500));
      const scroller = setupScroller();
      await loadPages(fetchSpy, scroller, 2);
      expect(screen.getByText('Paused')).toBeInTheDocument();

      // The page's clock starts at 0: no keyboard cursor move has scrolled the list yet
      const now = vi.spyOn(performance, 'now').mockReturnValue(100);
      try {
        scroller.toTop();
      } finally {
        now.mockRestore();
      }
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
    });

    it('does not trim scrolled-back history when live rows arrive while paused', async () => {
      virtualizerControl.edgeRows = 20;
      virtualizerControl.headOnly = true;
      const fetchSpy = mockHistory();
      renderStream();
      await waitFor(() => expect(bufferCount()).toBe(500));
      const scroller = setupScroller();
      await loadPages(fetchSpy, scroller, 5);
      expect(screen.getByText('Paused')).toBeInTheDocument();

      emitLive(600);
      await waitFor(() => expect(bufferCount()).toBe(3100));
      await waitFor(() => expect(screen.getByText(/600 new logs at top/)).toBeInTheDocument());
    });

    it('holds live rows back while scrolled back with a full buffer and adds them on resume', async () => {
      virtualizerControl.edgeRows = 20;
      virtualizerControl.headOnly = true;
      // Large pages so the 20,000-row scrollback buffer fills in a few loads
      const fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(async (params: any) => {
        const offset = params.offset ?? 0;
        return makeLogListResult({
          logs: Array.from({ length: 5000 }, (_, i) => makeLog(100000 - offset - i, 'History')),
          total: 100000,
          limit: 500,
          offset,
        });
      });
      renderStream();
      // Auto-scroll is on at first, so the first page is cut to the newest 3,000 rows
      await waitFor(() => expect(bufferCount()).toBe(3000));
      const scroller = setupScroller();
      for (const expected of [8000, 13000, 18000, 20000]) {
        scroller.toBottom();
        await waitFor(() => expect(bufferCount()).toBe(expected));
      }
      expect(screen.getByText(/Screen buffer limit reached/)).toBeInTheDocument();
      fetchSpy.mockClear();
      scroller.toBottom();
      expect(fetchSpy).not.toHaveBeenCalled();

      emitLive(10);
      await waitFor(() => expect(screen.getByText(/10 new logs at top/)).toBeInTheDocument());
      expect(bufferCount()).toBe(20000);
      expect(screen.queryByText('Live 200009')).toBeNull();

      scroller.toTop();
      await waitFor(() => expect(screen.getByText('Live 200009')).toBeInTheDocument());
      expect(bufferCount()).toBe(3000);
    });
  });

  it('anchors the scroll position with the mobile row height after crossing the breakpoint', async () => {
    // Only the width queries change: a desktop window narrowed past the breakpoint, not a touch screen
    const listeners: ((e: { matches: boolean }) => void)[] = [];
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: (_: string, cb: (e: { matches: boolean }) => void) => {
        if (query.includes('max-width')) listeners.push(cb);
      },
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as any;
    renderStream();
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());

    // Switch to the mobile layout
    act(() => listeners.forEach((cb) => cb({ matches: true })));
    await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());

    const scroller = document.querySelector('.overflow-y-auto') as HTMLElement;
    let top = 200;
    Object.defineProperty(scroller, 'scrollTop', { get: () => top, set: (v: number) => { top = v; }, configurable: true });
    fireEvent.scroll(scroller);
    expect(screen.getByRole('button', { name: 'Resume auto-scroll' })).toBeInTheDocument();

    const es = MockEventSource.instances[MockEventSource.instances.length - 1];
    act(() => {
      for (let i = 0; i < 3; i++) {
        es.emit('log', { ...sampleLogs[0], id: 900 + i, message: `Mobile anchored ${i}` });
      }
    });
    await waitFor(() => expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument());
    // 3 prepended mobile cards, not desktop rows
    expect(MOBILE_LOG_ROW_HEIGHT).not.toBe(DESKTOP_LOG_ROW_HEIGHT);
    await waitFor(() => expect(top).toBe(200 + 3 * MOBILE_LOG_ROW_HEIGHT));
  });

  describe('live rows while the user scrolls', () => {
    const useMobileLayout = () => {
      window.matchMedia = ((query: string) => ({
        matches: query.includes('max-width'),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })) as any;
    };

    // A scroll container whose scrollTop writes are recorded; the reader starts 200 px down (paused)
    const setupPausedScroller = () => {
      const scroller = document.querySelector('.overflow-y-auto') as HTMLElement;
      const state = { top: 200, writes: [] as number[] };
      Object.defineProperty(scroller, 'scrollTop', {
        get: () => state.top,
        set: (v: number) => { state.top = v; state.writes.push(v); },
        configurable: true,
      });
      fireEvent.scroll(scroller);
      expect(screen.getByRole('button', { name: /^(Paused|Resume auto-scroll)$/ })).toBeInTheDocument();
      return { scroller, state };
    };

    const emitLive = (ids: number[]) => {
      const es = MockEventSource.instances[MockEventSource.instances.length - 1];
      act(() => {
        ids.forEach((id) => es.emit('log', { ...sampleLogs[0], id, message: `Held live ${id}` }));
      });
    };

    const shownLiveRows = () => screen.queryAllByText(/^Held live \d+$/).map((el) => el.textContent);

    it('holds new rows while a finger is down and adds them with one correction after it lifts', async () => {
      useMobileLayout();
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());
      const { scroller, state } = setupPausedScroller();

      vi.useFakeTimers();
      try {
        fireEvent.touchStart(scroller);
        // Three logs over a second and a half of dragging: each batch flushes, none may move the list
        for (const id of [901, 902, 903]) {
          emitLive([id]);
          await act(async () => {
            await vi.advanceTimersByTimeAsync(500);
          });
        }
        expect(state.writes).toEqual([]);
        expect(shownLiveRows()).toEqual([]);
        expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument();

        fireEvent.touchEnd(scroller);
        await act(async () => {
          await vi.advanceTimersByTimeAsync(100);
        });
        // Not yet: a glide may still follow the lift
        expect(state.writes).toEqual([]);
        await act(async () => {
          await vi.advanceTimersByTimeAsync(100);
        });
      } finally {
        vi.useRealTimers();
      }
      expect(state.writes).toEqual([200 + 3 * MOBILE_LOG_ROW_HEIGHT]);
      expect(shownLiveRows()).toEqual(['Held live 903', 'Held live 902', 'Held live 901']);
      expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument();
    });

    it('on a touch screen, holds new rows the whole time the list is paused and adds them when it resumes', async () => {
      // iOS Safari sends no touch events for a finger that stops a glide, and undoes a scrollTop write
      // made while that finger rests on its next move, so a paused touch-screen list must not change at all
      useTouchScreen();
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());
      const { scroller, state } = setupPausedScroller();

      vi.useFakeTimers();
      try {
        // A drag with no touch events, then the finger resting for two seconds while logs keep arriving
        for (let i = 0; i < 4; i++) {
          state.top += 10;
          fireEvent.scroll(scroller);
          await act(async () => {
            await vi.advanceTimersByTimeAsync(50);
          });
        }
        for (const id of [921, 922, 923, 924]) {
          emitLive([id]);
          await act(async () => {
            await vi.advanceTimersByTimeAsync(500);
          });
        }
        expect(state.writes).toEqual([]);
        expect(shownLiveRows()).toEqual([]);
        expect(screen.getByText(/4 new logs at top/)).toBeInTheDocument();
      } finally {
        vi.useRealTimers();
      }

      // Back at the top, auto-scroll resumes and the held rows join there
      state.top = 0;
      fireEvent.scroll(scroller);
      await waitFor(() => expect(shownLiveRows()).toEqual(['Held live 924', 'Held live 923', 'Held live 922', 'Held live 921']));
    });

    it('on a touch screen, resumes when a finger lifts with the list at the top', async () => {
      useTouchScreen();
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());
      const { scroller, state } = setupPausedScroller();
      emitLive([931, 932]);
      await waitFor(() => expect(screen.getByText(/2 new logs at top/)).toBeInTheDocument());
      // A slow drag back to the top with the finger down: no scroll event after the lift
      fireEvent.touchStart(scroller);
      state.top = 0;
      fireEvent.scroll(scroller);
      expect(screen.getByRole('button', { name: 'Resume auto-scroll' })).toBeInTheDocument();
      fireEvent.touchEnd(scroller);
      await waitFor(() => expect(shownLiveRows()).toEqual(['Held live 932', 'Held live 931']));
      expect(screen.queryByRole('button', { name: 'Resume auto-scroll' })).toBeNull();
    });

    it('on a touch screen, keeps held rows when the live stream reconnects', async () => {
      useTouchScreen();
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());
      const { scroller, state } = setupPausedScroller();
      emitLive([941, 942]);
      await waitFor(() => expect(screen.getByText(/2 new logs at top/)).toBeInTheDocument());
      const es = MockEventSource.instances[MockEventSource.instances.length - 1] as any;
      es.readyState = 2;
      act(() => {
        es.onerror?.(new Event('error'));
      });
      const before = MockEventSource.instances.length;
      fireEvent.click(screen.getByRole('button', { name: 'Reconnect' }));
      await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(before));
      emitLive([943]);
      await waitFor(() => expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument());
      state.top = 0;
      fireEvent.scroll(scroller);
      await waitFor(() => expect(shownLiveRows()).toEqual(['Held live 943', 'Held live 942', 'Held live 941']));
    });

    it('holds new rows during a glide after the finger lifts', async () => {
      useMobileLayout();
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());
      const { scroller, state } = setupPausedScroller();

      vi.useFakeTimers();
      try {
        fireEvent.touchStart(scroller);
        fireEvent.touchEnd(scroller);
        // The list keeps gliding: a scroll event every 50 ms for 600 ms while logs arrive
        for (let i = 0; i < 12; i++) {
          if (i % 4 === 0) emitLive([910 + i]);
          state.top += 10;
          fireEvent.scroll(scroller);
          await act(async () => {
            await vi.advanceTimersByTimeAsync(50);
          });
        }
        expect(state.writes).toEqual([]);
        expect(shownLiveRows()).toEqual([]);
        await act(async () => {
          await vi.advanceTimersByTimeAsync(200);
        });
      } finally {
        vi.useRealTimers();
      }
      expect(state.writes).toEqual([320 + 3 * MOBILE_LOG_ROW_HEIGHT]);
      expect(shownLiveRows()).toEqual(['Held live 918', 'Held live 914', 'Held live 910']);
    });

    it('keeps auto-scroll on while the Paused button scrolls back to the top as logs arrive', async () => {
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      const { scroller, state } = setupPausedScroller();
      const scrollTo = vi.fn();
      (scroller as any).scrollTo = scrollTo;

      fireEvent.click(screen.getByText('Paused'));
      expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: 'smooth' });
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();

      // The smooth scroll is half way up when the next log arrives
      state.top = 100;
      fireEvent.scroll(scroller);
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
      state.writes = [];
      emitLive([920]);
      await waitFor(() => expect(screen.getByText('Held live 920')).toBeInTheDocument());
      // The new row snaps the list to the top instead of pushing the reader down
      await waitFor(() => expect(state.writes.length).toBeGreaterThan(0));
      expect(state.writes.every((v) => v === 0)).toBe(true);
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
    });

    it('lets the user pause again by scrolling down after the scroll to the top', async () => {
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      const { scroller, state } = setupPausedScroller();
      (scroller as any).scrollTo = vi.fn();

      fireEvent.click(screen.getByText('Paused'));
      state.top = 0;
      fireEvent.scroll(scroller);
      state.top = 150;
      fireEvent.scroll(scroller);
      expect(screen.getByText('Paused')).toBeInTheDocument();
    });

    it('lets a finger take over from the scroll to the top', async () => {
      renderStream();
      await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
      const { scroller, state } = setupPausedScroller();
      (scroller as any).scrollTo = vi.fn();

      fireEvent.click(screen.getByText('Paused'));
      fireEvent.touchStart(scroller);
      state.top = 150;
      fireEvent.scroll(scroller);
      expect(screen.getByText('Paused')).toBeInTheDocument();
    });
  });

  it('keys virtual rows by log id so prepending a batch keeps existing rows', async () => {
    renderStream();
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
    const getItemKey = virtualizerControl.lastOptions.getItemKey;
    expect(typeof getItemKey).toBe('function');
    expect(getItemKey(0)).toBe(101);
    expect(getItemKey(3)).toBe(104);
  });

  it('aborts a superseded log request when a new one starts', async () => {
    const signals: AbortSignal[] = [];
    vi.spyOn(logsApi, 'fetchLogs').mockImplementation((_params: any, options?: { signal?: AbortSignal }) => {
      if (options?.signal) signals.push(options.signal);
      return new Promise(() => {});
    });
    renderStream();
    await waitFor(() => expect(signals.length).toBe(1));
    fireEvent.click(screen.getByLabelText('Search now'));
    await waitFor(() => expect(signals.length).toBe(2));
    expect(signals[0].aborted).toBe(true);
    expect(signals[1].aborted).toBe(false);
  });

  describe('logs that arrive while a hidden tab has paused the stream', () => {
    const missedLog = (id: number): LogEntry => ({
      ...sampleLogs[0],
      id,
      timestamp: new Date(Date.UTC(2026, 8, 3, 15, 0, 0) + id).toISOString(),
      message: `Missed while hidden ${id}`,
    });

    // Scrolled back 200px (auto-scroll paused), hidden past the pause, then visible again
    const scrollBackHideAndReturn = async (beforeReturn: () => void, afterPause?: () => Promise<void>) => {
      const scroller = document.querySelector('.overflow-y-auto') as HTMLElement;
      let top = 200;
      Object.defineProperty(scroller, 'scrollTop', { get: () => top, set: (v: number) => { top = v; }, configurable: true });
      Object.defineProperty(scroller, 'scrollHeight', { get: () => 10000, configurable: true });
      Object.defineProperty(scroller, 'clientHeight', { get: () => 500, configurable: true });
      fireEvent.scroll(scroller);
      expect(screen.getByRole('button', { name: /^(Paused|Resume auto-scroll)$/ })).toBeInTheDocument();
      if (afterPause) await afterPause();

      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(SSE_HIDDEN_PAUSE_MS + 500);
      });
      const streamsWhileHidden = MockEventSource.instances.length;
      beforeReturn();
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      return {
        streamsWhileHidden,
        scrollTop: () => top,
        toTop: () => { top = 0; fireEvent.scroll(scroller); },
      };
    };

    it('on a touch screen, keeps the rows held before the pause and counts each missed log once', async () => {
      useTouchScreen();
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        await waitFor(() => expect(screen.queryByText('TIMESTAMP')).toBeNull());
        const ret = await scrollBackHideAndReturn(
          () => {
            // The server's newest page: one log missed while hidden, then the two held ones, then the list
            vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
              logs: [missedLog(303), missedLog(302), missedLog(301), ...sampleLogs],
              total: sampleLogs.length + 3,
              limit: 500,
              offset: 0,
            }));
          },
          async () => {
            const es = MockEventSource.instances[MockEventSource.instances.length - 1];
            act(() => {
              es.emit('log', missedLog(301));
              es.emit('log', missedLog(302));
            });
            await waitFor(() => expect(screen.getByText(/2 new logs at top/)).toBeInTheDocument());
          },
        );
        await waitFor(() => expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument());
        ret.toTop();
        await waitFor(() => expect(document.querySelectorAll('.log-row').length).toBe(7));
        const missed = [...document.querySelectorAll('.log-row')].map((r) => r.textContent ?? '').filter((t) => t.includes('Missed while hidden'));
        expect(missed).toHaveLength(3);
        expect(missed[0]).toContain('Missed while hidden 303');
        expect(missed[2]).toContain('Missed while hidden 301');
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it('adds them at the top of a scrolled-back list, counted in the banner, before reconnecting', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        const ret = await scrollBackHideAndReturn(() => {
          vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
            logs: [missedLog(203), missedLog(202), missedLog(201), ...sampleLogs],
            total: sampleLogs.length + 3,
            limit: 500,
            offset: 0,
          }));
        });
        await waitFor(() => expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument());
        const rows = document.querySelectorAll('.log-row');
        expect(rows.length).toBe(7);
        expect(rows[0]).toHaveTextContent('Missed while hidden 203');
        expect(rows[3]).toHaveTextContent('Nginx upstream connection timeout');
        // The rows in view stay put: the list moves down by the added rows
        await waitFor(() => expect(ret.scrollTop()).toBe(200 + 3 * DESKTOP_LOG_ROW_HEIGHT));
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(ret.streamsWhileHidden));
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    // The reopened stream answers: from here on it delivers every new log
    const openStream = async () => {
      const es = MockEventSource.instances[MockEventSource.instances.length - 1];
      await act(async () => {
        (es as unknown as { onopen: (() => void) | null }).onopen?.();
      });
      return es;
    };
    const missedRows = () =>
      [...document.querySelectorAll('.log-row')].map((r) => /Missed while hidden (\d+)/.exec(r.textContent ?? '')?.[1]).filter(Boolean);

    it.each([
      { name: 'scrolled back', scrolledBack: true },
      { name: 'with auto-scroll on', scrolledBack: false },
    ])('adds the logs stored between the catch-up and the reopened stream once, in order ($name)', async ({ scrolledBack }) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        const page = (ids: number[]) => makeLogListResult({
          logs: [...ids.map(missedLog), ...sampleLogs], total: sampleLogs.length + ids.length, limit: 500, offset: 0,
        });
        const returnToTab = await scrollBackHideAndReturn(
          () => { vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(page([501])); },
          scrolledBack ? undefined : async () => { fireEvent.click(screen.getByRole('button', { name: /^(Paused|Resume auto-scroll)$/ })); },
        );
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(returnToTab.streamsWhileHidden));
        await waitFor(() => expect(missedRows()).toEqual(['501']));

        // 502 and 503 were stored before the stream opened; 504 comes over it before the page answers, which has it too
        let answer!: () => void;
        const fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(
          () => new Promise((resolve) => { answer = () => resolve(page([504, 503, 502, 501])); }),
        );
        fetchSpy.mockClear();
        const es = await openStream();
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        act(() => es.emit('log', missedLog(504)));
        await act(async () => { await vi.advanceTimersByTimeAsync(300); });
        expect(missedRows()).toEqual(['501']);
        await act(async () => { answer(); });
        await waitFor(() => expect(missedRows()).toEqual(['504', '503', '502', '501']));
        if (scrolledBack) expect(screen.getByText(/4 new logs at top/)).toBeInTheDocument();

        // The gap is read once: a browser reconnect of the same stream asks for nothing
        act(() => es.emit('log', missedLog(505)));
        await openStream();
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        await waitFor(() => expect(missedRows()[0]).toBe('505'));
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it.each([
      { name: 'the browser reconnects', readyState: 0 },
      { name: 'the Console opens a new stream', readyState: 2 },
    ])('adds the logs missed while the stream was broken, such as a LogShed restart ($name)', async ({ readyState }) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.spyOn(console, 'warn').mockImplementation(() => {});
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        const fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
          logs: [missedLog(902), missedLog(901), ...sampleLogs], total: 6, limit: 500, offset: 0,
        }));
        // The first opening has nothing to read again
        fetchSpy.mockClear();
        const es = await openStream();
        expect(fetchSpy).not.toHaveBeenCalled();
        const streams = MockEventSource.instances.length;
        await act(async () => {
          es.readyState = readyState;
          es.onerror?.(new Event('error'));
          await vi.advanceTimersByTimeAsync(2500);
        });
        expect(MockEventSource.instances.length).toBe(readyState === 2 ? streams + 1 : streams);
        expect(missedRows()).toEqual([]);
        await openStream();
        await waitFor(() => expect(missedRows()).toEqual(['902', '901']));
        expect(fetchSpy).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('replaces the list with the newest page when 500 or more logs were missed, and keeps the live logs', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.spyOn(console, 'warn').mockImplementation(() => {});
      virtualizerControl.edgeRows = 5;
      virtualizerControl.headOnly = true;
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        let answer!: () => void;
        const fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(() => new Promise((resolve) => {
          answer = () => resolve(makeLogListResult({
            logs: Array.from({ length: 500 }, (_, i) => missedLog(5000 - i)), total: 9000, limit: 500, offset: 0,
          }));
        }));
        fetchSpy.mockClear();
        const es = MockEventSource.instances[MockEventSource.instances.length - 1];
        await act(async () => { es.readyState = 0; es.onerror?.(new Event('error')); });
        await openStream();
        // 5000 is in the page too; 5001 came after it
        act(() => { es.emit('log', missedLog(5000)); es.emit('log', missedLog(5001)); });
        await act(async () => { answer(); });
        await waitFor(() => expect(missedRows().slice(0, 3)).toEqual(['5001', '5000', '4999']));
        expect(screen.queryByText('Nginx upstream connection timeout')).toBeNull();
        expect(Number(screen.getByText(/Screen Buffer:/).textContent!.replace(/[^0-9]/g, ''))).toBe(501);
        // One request: the page read for the gap is the page shown
        expect(fetchSpy).toHaveBeenCalledTimes(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('leaves rows cleared from the screen cleared when the stream breaks and opens again', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.spyOn(console, 'warn').mockImplementation(() => {});
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        fireEvent.click(getByTooltip(document.body, /Clear screen buffer/i));
        await waitFor(() => expect(document.querySelectorAll('.log-row').length).toBe(0));
        vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
          logs: [missedLog(1001), ...sampleLogs], total: 5, limit: 500, offset: 0,
        }));
        const es = MockEventSource.instances[MockEventSource.instances.length - 1];
        await act(async () => { es.readyState = 0; es.onerror?.(new Event('error')); });
        await openStream();
        await waitFor(() => expect(missedRows()).toEqual(['1001']));
        expect(document.querySelectorAll('.log-row').length).toBe(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('keeps the logs a stream delivered before it broke during the read of the gap', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.spyOn(console, 'warn').mockImplementation(() => {});
      vi.spyOn(console, 'error').mockImplementation(() => {});
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        // No read of the gap answers
        vi.spyOn(logsApi, 'fetchLogs').mockImplementation((_params: any, options?: { signal?: AbortSignal }) =>
          new Promise((_, reject) => { options?.signal?.addEventListener('abort', () => reject(new Error('aborted'))); }));
        const es = MockEventSource.instances[MockEventSource.instances.length - 1];
        const breakStream = () => act(async () => { es.readyState = 0; es.onerror?.(new Event('error')); });
        await breakStream();
        await openStream();
        act(() => es.emit('log', missedLog(951)));
        await breakStream();
        await openStream();
        act(() => es.emit('log', missedLog(952)));
        await act(async () => { await vi.advanceTimersByTimeAsync(3500); });
        await waitFor(() => expect(missedRows()).toEqual(['952', '951']));
      } finally {
        vi.useRealTimers();
      }
    });

    it('does not hold live logs longer than 3 seconds for a slow read of the gap', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.spyOn(console, 'error').mockImplementation(() => {});
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        const ret = await scrollBackHideAndReturn(() => {
          vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: [...sampleLogs], total: 4, limit: 500, offset: 0 }));
        });
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(ret.streamsWhileHidden));
        // Never answers, but ends when aborted, as fetch does
        vi.spyOn(logsApi, 'fetchLogs').mockImplementation((_params: any, options?: { signal?: AbortSignal }) =>
          new Promise((_, reject) => { options?.signal?.addEventListener('abort', () => reject(new Error('aborted'))); }));
        const es = await openStream();
        act(() => es.emit('log', missedLog(701)));
        await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
        expect(missedRows()).toEqual([]);
        await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
        await waitFor(() => expect(missedRows()).toEqual(['701']));
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it('lists each log once when a filter change reloads the list during the read of the gap', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        const ret = await scrollBackHideAndReturn(() => {
          vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: [...sampleLogs], total: 4, limit: 500, offset: 0 }));
        });
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(ret.streamsWhileHidden));
        // The new list starts loading, then the stream opens and reads the gap; the list answers first
        const answers: Array<() => void> = [];
        const page = makeLogListResult({ logs: [missedLog(802), missedLog(801), ...sampleLogs], total: 6, limit: 500, offset: 0 });
        vi.spyOn(logsApi, 'fetchLogs').mockImplementation(() => new Promise((resolve) => { answers.push(() => resolve(page)); }));
        fireEvent.click(screen.getByLabelText('Search now'));
        await waitFor(() => expect(answers.length).toBe(1));
        const es = await openStream();
        expect(answers.length).toBe(2);
        act(() => es.emit('log', missedLog(802)));
        await act(async () => { answers[0](); });
        await waitFor(() => expect(missedRows()).toEqual(['802', '801']));
        await act(async () => { answers[1](); });
        await act(async () => { await vi.advanceTimersByTimeAsync(300); });
        expect(missedRows()).toEqual(['802', '801']);
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it('shows the logs the reopened stream delivered when reading the gap fails', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      vi.spyOn(console, 'error').mockImplementation(() => {});
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        const ret = await scrollBackHideAndReturn(() => {
          vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: [...sampleLogs], total: 4, limit: 500, offset: 0 }));
        });
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(ret.streamsWhileHidden));
        let fail!: () => void;
        vi.spyOn(logsApi, 'fetchLogs').mockImplementation(() => new Promise((_, reject) => { fail = () => reject(new Error('offline')); }));
        const es = await openStream();
        act(() => es.emit('log', missedLog(601)));
        await act(async () => { fail(); });
        await waitFor(() => expect(missedRows()).toEqual(['601']));
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it('catches up once when a back-forward cache restore and the tab turning visible both ask for it', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        let fetchSpy: ReturnType<typeof vi.spyOn> | null = null;
        let streamsWhileHidden = 0;
        // The newest page arrives only after both events, as a real request would
        const pending: Array<() => void> = [];
        await scrollBackHideAndReturn(() => {
          const page = makeLogListResult({
            logs: [missedLog(403), missedLog(402), missedLog(401), ...sampleLogs],
            total: sampleLogs.length + 3,
            limit: 500,
            offset: 0,
          });
          fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(
            () => new Promise((resolve) => pending.push(() => resolve(page))),
          );
          fetchSpy.mockClear();
          // The paused page goes into the back-forward cache, and comes back from it as it turns visible
          act(() => {
            window.dispatchEvent(new Event('pagehide'));
          });
          streamsWhileHidden = MockEventSource.instances.length;
          const pageshow = new Event('pageshow') as PageTransitionEvent;
          Object.defineProperty(pageshow, 'persisted', { value: true });
          Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
          act(() => {
            window.dispatchEvent(pageshow);
          });
        });
        await act(async () => {
          pending.forEach((release) => release());
        });
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(streamsWhileHidden));
        await act(async () => {
          await vi.advanceTimersByTimeAsync(500);
        });
        expect(screen.getByText(/3 new logs at top/)).toBeInTheDocument();
        const missed = [...document.querySelectorAll('.log-row')].map((r) => r.textContent ?? '').filter((t) => t.includes('Missed while hidden'));
        expect(missed).toHaveLength(3);
        expect(fetchSpy!).toHaveBeenCalledTimes(1);
        expect(MockEventSource.instances.length).toBe(streamsWhileHidden + 1);
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it('catches up afresh after the next pause when an earlier catch-up never finished', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        let hung: (() => void) | null = null;
        const ret = await scrollBackHideAndReturn(() => {
          // A request on a dead connection that never answers
          vi.spyOn(logsApi, 'fetchLogs').mockImplementation(() => new Promise((resolve) => {
            hung = () => resolve(makeLogListResult({ logs: [missedLog(501), ...sampleLogs], total: sampleLogs.length + 1, limit: 500, offset: 0 }));
          }));
        });
        await act(async () => {
          await vi.advanceTimersByTimeAsync(500);
        });
        expect(MockEventSource.instances.length).toBe(ret.streamsWhileHidden);

        // Hidden again past the pause, then back: this return fetches for itself and reconnects
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
        act(() => {
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await act(async () => {
          await vi.advanceTimersByTimeAsync(SSE_HIDDEN_PAUSE_MS + 500);
        });
        const fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({
          logs: [missedLog(602), missedLog(601), ...sampleLogs],
          total: sampleLogs.length + 2,
          limit: 500,
          offset: 0,
        }));
        fetchSpy.mockClear();
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        await act(async () => {
          document.dispatchEvent(new Event('visibilitychange'));
        });
        await waitFor(() => expect(MockEventSource.instances.length).toBe(ret.streamsWhileHidden + 1));
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        await waitFor(() => expect(screen.getByText(/2 new logs at top/)).toBeInTheDocument());

        // The old request answering late adds nothing: its rows belong to a pause already caught up
        await act(async () => {
          hung!();
          await vi.advanceTimersByTimeAsync(500);
        });
        expect(screen.getByText(/2 new logs at top/)).toBeInTheDocument();
        expect(screen.queryByText('Missed while hidden 501')).toBeNull();
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });

    it('counts them and reloads when auto-scroll resumes, when too many arrived to join the list', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        renderStream();
        await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
        let fetchSpy: ReturnType<typeof vi.spyOn> | null = null;
        const ret = await scrollBackHideAndReturn(() => {
          // Every page is newer than the list: no page meets a listed row
          fetchSpy = vi.spyOn(logsApi, 'fetchLogs').mockImplementation(async (params: any) => {
            const offset = params.offset ?? 0;
            return makeLogListResult({
              logs: Array.from({ length: 500 }, (_, i) => missedLog(100000 - offset - i)),
              total: 100000,
              limit: 500,
              offset,
            });
          });
          fetchSpy.mockClear();
        });
        await waitFor(() => expect(screen.getByText(/5000 new logs at top/)).toBeInTheDocument());
        expect(fetchSpy!).toHaveBeenCalledTimes(10);
        // Nothing joined the list, so it has no gap
        expect(document.querySelectorAll('.log-row').length).toBe(4);
        await waitFor(() => expect(MockEventSource.instances.length).toBeGreaterThan(ret.streamsWhileHidden));
        // The opened stream does not count or fetch them again
        await openStream();
        await act(async () => { await vi.advanceTimersByTimeAsync(300); });
        expect(screen.getByText(/5000 new logs at top/)).toBeInTheDocument();
        expect(fetchSpy!).toHaveBeenCalledTimes(10);

        // Back at the top: the list reloads with the newest logs
        ret.toTop();
        await waitFor(() => expect(fetchSpy!).toHaveBeenCalledTimes(11));
        await waitFor(() => expect(screen.getByText('Missed while hidden 100000')).toBeInTheDocument());
      } finally {
        Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
        vi.useRealTimers();
      }
    });
  });
});

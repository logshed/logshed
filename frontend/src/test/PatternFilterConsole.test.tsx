// The Console with a pattern filter on: the volume chart's note, and pages read from the server's cursor.
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { LiveLogStream } from '../components/logs/LiveLogStream.tsx';
import * as logsApi from '../api/logs.ts';
import * as patternsApi from '../api/patterns.ts';
import { renderWithContext, sampleLogs, setupConsoleMocks } from './liveLogStreamSetup.tsx';
import { makeLogListResult } from './apiFixtures.ts';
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
    window.localStorage.clear();
  });

  it('shows a note in place of the volume chart', async () => {
    window.localStorage.setItem('logshed.console.histogram.v1', 'true');
    window.history.replaceState(null, '', '/?pattern=7');
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    expect(await screen.findByTestId('histogram-pattern-note')).toBeInTheDocument();
    expect(screen.queryByTestId('volume-histogram-placeholder')).toBeNull();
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
});

import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { DeleteLogsCard, PREVIEW_DEBOUNCE_MS } from '../components/storage/DeleteLogsCard.tsx';
import * as logsApi from '../api/logs.ts';
import * as settingsApi from '../api/settings.ts';
import { setBrowserTimeZone } from './browserTimeZone.ts';
import { makeLogEntry, makeLogFacetsResponse, makeSystemSettings } from './apiFixtures.ts';
import { getAllByTooltip } from './tooltipQueries.ts';

// Runs the preview debounce at once instead of waiting it out
const passPreviewDebounce = () => act(() => vi.advanceTimersByTimeAsync(PREVIEW_DEBOUNCE_MS));

describe('DeleteLogsCard Component', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.clearAllMocks();
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({
      sources: ['server-1', 'server-2'],
      apps: ['nginx', 'postgres'],
      host_to_apps: {},
      app_to_hosts: {},
    }));
  });

  it('renders card with None defaults and does not target all logs initially', async () => {
    render(<DeleteLogsCard />);
    // Let the host and app lists load
    await act(async () => {});

    expect(screen.getByRole('heading', { name: /Targeted Log Deletion/i })).toBeInTheDocument();
    expect(screen.getByText(/Host \/ IP \(Optional\)/i)).toBeInTheDocument();
    expect(screen.getByText(/App \/ Container \(Optional\)/i)).toBeInTheDocument();
    expect(screen.getByText('All Time')).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/e\.g\. timeout, connection reset, error/i)).toBeInTheDocument();

    // Default dropdown titles should be "None"
    const noneElements = getAllByTooltip(document.body, 'None');
    expect(noneElements.length).toBeGreaterThanOrEqual(2);

    // Initial state should indicate no criteria selected and no high-risk warning
    expect(screen.getByText(/Select criteria above to preview logs targeted for deletion/i)).toBeInTheDocument();
    expect(screen.getByText(/No criteria selected/i)).toBeInTheDocument();
    expect(screen.queryByText(/High Risk Operation Confirmation/i)).not.toBeInTheDocument();

    const deleteBtn = screen.getByRole('button', { name: /Delete Matching Logs/i });
    expect(deleteBtn).toBeDisabled();
  });

  it('updates preview count when a host filter is selected', async () => {
    const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs')
      .mockResolvedValueOnce({ matched_count: 25 });

    render(<DeleteLogsCard />);

    // Open Host dropdown
    const hostTrigger = getAllByTooltip(document.body, 'None')[0];
    fireEvent.click(hostTrigger);

    // Click 'server-1' option
    const option = await screen.findByText('server-1');
    fireEvent.click(option);
    await passPreviewDebounce();

    await waitFor(() => {
      expect(screen.getByTestId('matched-count-display')).toHaveTextContent('25');
    });

    expect(previewSpy).toHaveBeenCalledWith(expect.objectContaining({
      sources: ['server-1'],
    }));
  });

  it('enforces typed confirmation for high risk / all logs and deletes successfully', async () => {
    vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 800 });
    const deleteSpy = vi.spyOn(logsApi, 'deleteLogs').mockResolvedValue({
      status: 'ok',
      deleted_count: 800,
      message: 'Deleted 800 logs.',
    });
    const onLogsDeletedMock = vi.fn();

    render(<DeleteLogsCard onLogsDeleted={onLogsDeletedMock} />);

    // Click 'All Time' to target all logs
    const allTimeBtn = screen.getByRole('button', { name: 'All Time' });
    fireEvent.click(allTimeBtn);
    await passPreviewDebounce();

    await waitFor(() => {
      expect(screen.getByTestId('matched-count-display')).toHaveTextContent('800');
    });

    // High risk banner must appear
    expect(screen.getByText(/High Risk Operation Confirmation/i)).toBeInTheDocument();

    const deleteBtn = screen.getByRole('button', { name: /Delete Matching Logs/i });
    expect(deleteBtn).toBeDisabled();

    // Type incorrect confirmation
    const confirmInput = screen.getByPlaceholderText('Type DELETE to confirm');
    fireEvent.change(confirmInput, { target: { value: 'WRONG' } });
    expect(deleteBtn).toBeDisabled();

    // Type correct confirmation
    fireEvent.change(confirmInput, { target: { value: 'DELETE' } });
    expect(deleteBtn).not.toBeDisabled();

    // Click Delete
    fireEvent.click(deleteBtn);

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(expect.objectContaining({
        delete_all: true,
      }));
      expect(onLogsDeletedMock).toHaveBeenCalled();
      expect(screen.getByText('Successfully deleted 800 logs.')).toBeInTheDocument();
    });
  });

  it('resets criteria back to defaults when Reset Criteria is clicked', async () => {
    vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 10 });

    render(<DeleteLogsCard />);
    // Let the host and app lists load
    await act(async () => {});

    // Change time preset to '7d'
    const sevenDayBtn = screen.getByRole('button', { name: 'Past 7 Days' });
    fireEvent.click(sevenDayBtn);

    const queryInput = screen.getByPlaceholderText(/e\.g\. timeout, connection reset, error/i);
    fireEvent.change(queryInput, { target: { value: 'fatal exception' } });

    expect(queryInput).toHaveValue('fatal exception');

    const resetBtn = screen.getByRole('button', { name: /Reset Criteria/i });
    fireEvent.click(resetBtn);

    expect(queryInput).toHaveValue('');
    expect(screen.getByText(/Select criteria above to preview logs targeted for deletion/i)).toBeInTheDocument();
  });

  it('waits for a From or To time before previewing a custom range on its own', async () => {
    const EMPTY = 'Deletion request must specify at least one filter criterion or set delete_all=True.';
    // Refuses a request with no criteria, as the server does
    const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs').mockImplementation(async (req) => {
      if (!req.from && !req.to) throw new Error(EMPTY);
      return { matched_count: 4 };
    });
    const { container } = render(<DeleteLogsCard />);
    await act(async () => {});

    fireEvent.click(screen.getByRole('button', { name: 'Custom Range' }));
    await passPreviewDebounce();

    expect(previewSpy).not.toHaveBeenCalled();
    expect(screen.queryByText(EMPTY)).not.toBeInTheDocument();
    expect(screen.getByText(/No criteria selected/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Delete Matching Logs/i })).toBeDisabled();

    // Either end of the range is enough
    const [, toInput] = Array.from(container.querySelectorAll('input[type="datetime-local"]'));
    fireEvent.change(toInput, { target: { value: '2026-10-13T12:30' } });
    await passPreviewDebounce();

    await waitFor(() => {
      expect(screen.getByTestId('matched-count-display')).toHaveTextContent('4');
    });
    expect(previewSpy).toHaveBeenCalledTimes(1);
    expect(previewSpy).toHaveBeenCalledWith(expect.objectContaining({ from: undefined, to: expect.any(String) }));
  });

  it('previews a custom range with no times when another filter is set', async () => {
    const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 9 });
    render(<DeleteLogsCard />);
    await act(async () => {});

    fireEvent.change(screen.getByPlaceholderText(/e\.g\. timeout/i), { target: { value: 'timeout' } });
    fireEvent.click(screen.getByRole('button', { name: 'Custom Range' }));
    await passPreviewDebounce();

    await waitFor(() => {
      expect(screen.getByTestId('matched-count-display')).toHaveTextContent('9');
    });
    expect(previewSpy).toHaveBeenLastCalledWith(expect.objectContaining({ query: 'timeout', from: undefined, to: undefined }));
  });

  it('reads a custom range in the server time zone, not the browser one', async () => {
    const restoreTimeZone = setBrowserTimeZone('America/New_York');
    vi.spyOn(settingsApi, 'getCachedServerTimezone').mockReturnValue('Pacific/Kiritimati');
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({ server_timezone: 'Pacific/Kiritimati' }));
    const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 3 });
    const deleteSpy = vi.spyOn(logsApi, 'deleteLogs').mockResolvedValue({
      status: 'ok',
      deleted_count: 3,
      message: 'Deleted 3 logs.',
    });
    try {
      const { container } = render(<DeleteLogsCard />);
      await act(async () => {});

      fireEvent.click(screen.getByRole('button', { name: 'Custom Range' }));
      const [fromInput, toInput] = Array.from(container.querySelectorAll('input[type="datetime-local"]'));
      // Kiritimati is UTC+14 all year
      fireEvent.change(fromInput, { target: { value: '2026-10-13T10:00' } });
      fireEvent.change(toInput, { target: { value: '2026-10-13T12:30' } });
      await passPreviewDebounce();

      await waitFor(() => {
        expect(screen.getByTestId('matched-count-display')).toHaveTextContent('3');
      });
      expect(previewSpy).toHaveBeenLastCalledWith(expect.objectContaining({
        from: '2026-10-12T20:00:00.000Z',
        to: '2026-10-12T22:30:00.000Z',
      }));

      fireEvent.click(screen.getByRole('button', { name: /Delete Matching Logs/i }));
      await waitFor(() => expect(deleteSpy).toHaveBeenCalled());
      expect(deleteSpy).toHaveBeenCalledWith(expect.objectContaining({
        from: '2026-10-12T20:00:00.000Z',
        to: '2026-10-12T22:30:00.000Z',
      }));
      await waitFor(() => expect(screen.getByText('Successfully deleted 3 logs.')).toBeInTheDocument());
      // The fields say which zone they are read in
      expect(fromInput).toHaveAccessibleName('From (Pacific/Kiritimati)');
      expect(toInput).toHaveAccessibleName('To (Pacific/Kiritimati)');
    } finally {
      restoreTimeZone();
    }
  });

  it('filters preview and deletion by one or more exact severities and resets them', async () => {
    const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 12 });
    const deleteSpy = vi.spyOn(logsApi, 'deleteLogs').mockResolvedValue({
      status: 'ok',
      deleted_count: 12,
      message: 'Deleted 12 logs.',
    });

    render(<DeleteLogsCard />);
    await act(async () => {});

    const infoBtn = screen.getByRole('button', { name: 'Info' });
    const debugBtn = screen.getByRole('button', { name: 'Debug' });
    expect(infoBtn).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(infoBtn);
    expect(infoBtn).toHaveAttribute('aria-pressed', 'true');
    await passPreviewDebounce();

    await waitFor(() => {
      expect(previewSpy).toHaveBeenLastCalledWith(expect.objectContaining({
        severities: [6],
        delete_all: undefined,
      }));
    });

    // Adding Debug and All Time still sends filtered criteria, never delete_all
    fireEvent.click(debugBtn);
    fireEvent.click(screen.getByRole('button', { name: 'All Time' }));
    await passPreviewDebounce();

    await waitFor(() => {
      expect(previewSpy).toHaveBeenLastCalledWith(expect.objectContaining({
        severities: [6, 7],
        delete_all: undefined,
      }));
    });

    fireEvent.click(screen.getByRole('button', { name: /Delete Matching Logs/i }));
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(expect.objectContaining({
        severities: [6, 7],
        delete_all: undefined,
      }));
    });

    // Reset Criteria clears selected severities
    fireEvent.click(screen.getByRole('button', { name: /Reset Criteria/i }));
    expect(infoBtn).toHaveAttribute('aria-pressed', 'false');
    expect(debugBtn).toHaveAttribute('aria-pressed', 'false');
  });

  describe('A count made for other criteria', () => {
    const deleteButton = () => screen.getByRole('button', { name: /Delete Matching Logs/i });

    it('is cleared at once when the criteria change, so Delete waits for the new count', async () => {
      const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs')
        .mockResolvedValueOnce({ matched_count: 40 })
        .mockResolvedValueOnce({ matched_count: 600 });
      render(<DeleteLogsCard />);
      await act(async () => {});

      fireEvent.click(screen.getByRole('button', { name: 'Info' }));
      await passPreviewDebounce();
      await waitFor(() => expect(deleteButton()).toHaveTextContent('(40)'));
      expect(deleteButton()).toBeEnabled();

      // Within the debounce after a change: no count, Delete off
      fireEvent.click(screen.getByRole('button', { name: 'Debug' }));
      expect(deleteButton()).toBeDisabled();
      expect(deleteButton()).not.toHaveTextContent('(40)');
      expect(screen.queryByTestId('matched-count-display')).not.toBeInTheDocument();

      await passPreviewDebounce();
      await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('600'));
      expect(previewSpy).toHaveBeenCalledTimes(2);
      // 600 rows: the typed DELETE barrier applies
      expect(screen.getByText(/High Risk Operation Confirmation/i)).toBeInTheDocument();
      expect(deleteButton()).toBeDisabled();
    });

    it('is ignored when it answers after a newer request started', async () => {
      const answers: Array<(value: { matched_count: number }) => void> = [];
      vi.spyOn(logsApi, 'previewDeleteLogs').mockImplementation(
        () => new Promise((resolve) => { answers.push(resolve); }),
      );
      const deleteSpy = vi.spyOn(logsApi, 'deleteLogs');
      render(<DeleteLogsCard />);
      await act(async () => {});

      fireEvent.click(screen.getByRole('button', { name: 'Info' }));
      await passPreviewDebounce();
      fireEvent.click(screen.getByRole('button', { name: 'Debug' }));
      await passPreviewDebounce();
      await waitFor(() => expect(answers).toHaveLength(2));

      // The newer count first, then the older one late
      await act(async () => answers[1]({ matched_count: 600 }));
      await act(async () => answers[0]({ matched_count: 40 }));

      expect(screen.getByTestId('matched-count-display')).toHaveTextContent('600');
      expect(screen.getByText(/High Risk Operation Confirmation/i)).toBeInTheDocument();
      expect(deleteButton()).toBeDisabled();
      fireEvent.click(deleteButton());
      expect(deleteSpy).not.toHaveBeenCalled();
    });
  });

  it('counts the criteria shown after a delete, also when they changed while it ran', async () => {
    let finishDelete: (value: { status: string; deleted_count: number; message: string }) => void = () => {};
    vi.spyOn(logsApi, 'deleteLogs').mockImplementation(() => new Promise((resolve) => { finishDelete = resolve; }));
    const previewSpy = vi.spyOn(logsApi, 'previewDeleteLogs').mockImplementation(async (req) => ({
      matched_count: (req.severities ?? []).length * 10,
    }));
    render(<DeleteLogsCard />);
    await act(async () => {});

    fireEvent.click(screen.getByRole('button', { name: 'Info' }));
    await passPreviewDebounce();
    const deleteButton = () => screen.getByRole('button', { name: /Delete Matching Logs/i });
    await waitFor(() => expect(deleteButton()).toHaveTextContent('(10)'));
    fireEvent.click(deleteButton());

    // Debug added while the delete runs: its count arrives first
    fireEvent.click(screen.getByRole('button', { name: 'Debug' }));
    await passPreviewDebounce();
    await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('20'));

    await act(async () => finishDelete({ status: 'ok', deleted_count: 10, message: 'ok' }));
    await passPreviewDebounce();
    await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('20'));
    expect(previewSpy).toHaveBeenLastCalledWith(expect.objectContaining({ severities: [6, 7] }));
  });

  describe('Preview logs', () => {
    // Picks the search box's text, the quickest criterion to set
    const searchFor = async (text: string) => {
      fireEvent.change(screen.getByPlaceholderText(/e\.g\. timeout/i), { target: { value: text } });
      await passPreviewDebounce();
    };
    const rows = (start: number, n: number) => Array.from({ length: n }, (_, i) => makeLogEntry({
      id: start - i,
      timestamp: '2026-10-13T10:00:00Z',
      source_alias: 'pve1',
      app_name: 'nginx',
      severity: 6,
      message: `line ${start - i}`,
    }));

    it('is offered only when logs match', async () => {
      vi.spyOn(logsApi, 'previewDeleteLogs')
        .mockResolvedValueOnce({ matched_count: 0 })
        .mockResolvedValueOnce({ matched_count: 2 });
      render(<DeleteLogsCard />);
      expect(screen.queryByRole('button', { name: 'Preview logs' })).not.toBeInTheDocument();

      await searchFor('nothing');
      await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('0'));
      expect(screen.queryByRole('button', { name: 'Preview logs' })).not.toBeInTheDocument();

      await searchFor('timeout');
      await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('2'));
      expect(screen.getByRole('button', { name: 'Preview logs' })).toBeInTheDocument();
    });

    it('lists the newest matching logs, loads more and keeps the criteria when closed', async () => {
      vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 1234 });
      const rowsSpy = vi.spyOn(logsApi, 'previewDeleteLogRows')
        .mockResolvedValueOnce({ logs: rows(1234, 50), next_before_ts: '2026-10-13T10:00:00Z', next_before_id: 1185 })
        .mockResolvedValueOnce({ logs: rows(1184, 50), next_before_ts: '2026-10-13T10:00:00Z', next_before_id: 1135 });
      render(<DeleteLogsCard />);
      fireEvent.click(screen.getByRole('button', { name: 'Info' }));
      await searchFor('timeout');
      await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('1,234'));

      fireEvent.click(screen.getByRole('button', { name: 'Preview logs' }));
      const dialog = await screen.findByRole('dialog', { name: 'Logs to Delete' });
      await waitFor(() => expect(screen.getByTestId('delete-preview-summary'))
        .toHaveTextContent('Showing 50 of 1,234 matching logs, newest first.'));
      // The card's own criteria, unchanged
      expect(rowsSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({ query: 'timeout', severities: [6], delete_all: undefined }),
        { limit: 50 },
      );
      const shown = screen.getAllByTestId('delete-preview-row');
      expect(shown).toHaveLength(50);
      expect(shown[0]).toHaveTextContent('line 1234');
      expect(shown[0]).toHaveTextContent('pve1 / nginx');
      expect(shown[0]).toHaveTextContent('INFO');

      fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
      await waitFor(() => expect(screen.getAllByTestId('delete-preview-row')).toHaveLength(100));
      expect(rowsSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({ query: 'timeout' }),
        { limit: 50, before_ts: '2026-10-13T10:00:00Z', before_id: 1185 },
      );
      expect(screen.getAllByTestId('delete-preview-row')[50]).toHaveTextContent('line 1184');
      expect(screen.getByTestId('delete-preview-summary')).toHaveTextContent('Showing 100 of 1,234');
      expect(dialog).toBeInTheDocument();

      // Close: the criteria, the count and the typed confirmation stay as they were
      fireEvent.change(screen.getByLabelText('Type DELETE to confirm'), { target: { value: 'DEL' } });
      fireEvent.keyDown(document, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(screen.getByPlaceholderText(/e\.g\. timeout/i)).toHaveValue('timeout');
      expect(screen.getByRole('button', { name: 'Info' })).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByTestId('matched-count-display')).toHaveTextContent('1,234');
      expect(screen.getByLabelText('Type DELETE to confirm')).toHaveValue('DEL');
    });

    it('keeps focus on Load more while it loads, and moves it to the summary after the last page', async () => {
      vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 60 });
      let finish: (v: Awaited<ReturnType<typeof logsApi.previewDeleteLogRows>>) => void = () => {};
      vi.spyOn(logsApi, 'previewDeleteLogRows')
        .mockResolvedValueOnce({ logs: rows(60, 50), next_before_ts: '2026-10-13T10:00:00Z', next_before_id: 11 })
        .mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
      render(<DeleteLogsCard />);
      await searchFor('timeout');
      await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('60'));
      fireEvent.click(screen.getByRole('button', { name: 'Preview logs' }));
      await waitFor(() => expect(screen.getAllByTestId('delete-preview-row')).toHaveLength(50));

      const more = screen.getByRole('button', { name: 'Load more' });
      more.focus();
      fireEvent.click(more);
      const loading = await screen.findByRole('button', { name: 'Loading...' });
      expect(loading).toHaveAttribute('aria-disabled', 'true');
      expect(loading).toHaveFocus();
      // A second press while it loads asks nothing more
      fireEvent.click(loading);
      expect(logsApi.previewDeleteLogRows).toHaveBeenCalledTimes(2);

      await act(async () => finish({ logs: rows(10, 10), next_before_ts: null, next_before_id: null }));
      await waitFor(() => expect(screen.getByTestId('delete-preview-summary')).toHaveFocus());
      expect(screen.queryByRole('button', { name: /Load more|Loading/ })).not.toBeInTheDocument();
      expect(screen.getAllByTestId('delete-preview-row')).toHaveLength(60);
    });

    it('has no Load more on the last page and shows a failed page', async () => {
      vi.spyOn(logsApi, 'previewDeleteLogs').mockResolvedValue({ matched_count: 3 });
      vi.spyOn(logsApi, 'previewDeleteLogRows')
        .mockResolvedValueOnce({ logs: rows(3, 3), next_before_ts: null, next_before_id: null })
        .mockRejectedValueOnce(new Error('Database is busy'));
      render(<DeleteLogsCard />);
      await searchFor('timeout');
      await waitFor(() => expect(screen.getByTestId('matched-count-display')).toHaveTextContent('3'));

      fireEvent.click(screen.getByRole('button', { name: 'Preview logs' }));
      await waitFor(() => expect(screen.getAllByTestId('delete-preview-row')).toHaveLength(3));
      expect(screen.getByTestId('delete-preview-summary')).toHaveTextContent('Showing 3 of 3 matching logs');
      expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();

      // Opening again asks again, from the newest
      fireEvent.keyDown(document, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: 'Preview logs' }));
      expect(await screen.findByRole('alert')).toHaveTextContent('Database is busy');
      expect(screen.queryAllByTestId('delete-preview-row')).toHaveLength(0);
    });
  });
});

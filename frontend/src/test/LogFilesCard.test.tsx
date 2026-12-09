import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as settingsApi from '../api/settings.ts';
import { LOG_FILES_SHOWN, LogFilesCard } from '../components/storage/LogFilesCard.tsx';
import { dbSplitLabel } from '../components/storage/StorageCard.tsx';
import { LogFileItem, StorageMetricsResponse } from '../types.ts';
import { makeStorageMetricsResponse, makeSystemSettings } from './apiFixtures.ts';
import { helpText } from './tooltipQueries.ts';

function dayFile(day: string, state = 'sealed', logs = 1000): LogFileItem {
  return {
    day,
    file_name: `logs-${day}-UTC.db`,
    state,
    logs,
    size_bytes: 2 * 1024 * 1024,
    expires_at: new Date(Date.parse(`${day}T00:00:00Z`) + 15 * 86400_000).toISOString(),
  };
}

const openList = () => fireEvent.click(screen.getByRole('button', { name: 'Show the day files' }));

function days(count: number): LogFileItem[] {
  const day = (i: number) => new Date(Date.parse('2026-11-13T00:00:00Z') - i * 86400_000).toISOString().slice(0, 10);
  return Array.from({ length: count }, (_v, i) => dayFile(day(i), i === 0 ? 'open' : 'sealed'));
}

describe('LogFilesCard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    // The server's zone: London is on GMT in November, BST in summer
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({ retention_days: 14, server_timezone: 'Europe/London' }));
  });

  it('lists the newest days first with logs, size, state and expiry in server time', async () => {
    render(<LogFilesCard files={days(3)} retentionDays={14} />);
    openList();
    const rows = within(screen.getByRole('table', { name: 'Log files' })).getAllByRole('row').slice(1);
    expect(rows.map((r) => within(r).getAllByRole('cell')[0].firstChild?.textContent)).toEqual(['2026-11-13', '2026-11-12', '2026-11-11']);
    expect(within(rows[0]).getByText('open')).toBeInTheDocument();
    expect(within(rows[1]).getByText('sealed')).toBeInTheDocument();
    expect(within(rows[0]).getByText('1,000')).toBeInTheDocument();
    expect(within(rows[0]).getByText('2 MB')).toBeInTheDocument();
    await waitFor(() => expect(within(rows[0]).getByText('2026-11-28 00:00')).toBeInTheDocument());
    expect(helpText('Log Files')).toMatch(/deleted a whole day at a time, once the whole day is older than the retention of 14 days/);
  });

  it('shows the expiry in the server zone, not UTC, in summer', async () => {
    render(<LogFilesCard files={[dayFile('2026-07-01')]} />);
    openList();
    // 00:00 UTC on 16 July is 01:00 in London (BST)
    await waitFor(() => expect(within(screen.getByRole('table', { name: 'Log files' })).getByText('2026-07-16 01:00')).toBeInTheDocument());
  });

  it('shows seven days and the rest on request', () => {
    render(<LogFilesCard files={days(15)} />);
    openList();
    const table = screen.getByRole('table', { name: 'Log files' });
    expect(within(table).getAllByRole('row')).toHaveLength(LOG_FILES_SHOWN + 1);
    fireEvent.click(screen.getByRole('button', { name: 'Show all 15' }));
    expect(within(table).getAllByRole('row')).toHaveLength(16);
    fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }));
    expect(within(table).getAllByRole('row')).toHaveLength(LOG_FILES_SHOWN + 1);
  });

  it('has no Show all button when every day fits', () => {
    render(<LogFilesCard files={days(LOG_FILES_SHOWN)} />);
    openList();
    expect(screen.queryByRole('button', { name: /Show all/ })).not.toBeInTheDocument();
  });

  it('starts closed, with a summary of the days, their size and when the oldest goes', async () => {
    render(<LogFilesCard files={days(30)} retentionDays={30} />);
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Show all/ })).not.toBeInTheDocument();
    expect(screen.getByText('30 days')).toBeInTheDocument();
    const summary = screen.getByTestId('log-files-summary');
    // 30 files of 2 MB; the oldest is the last in the list, 29 days before 13 Nov
    expect(summary).toHaveTextContent('60 MB in day files.');
    await waitFor(() => expect(summary).toHaveTextContent('The oldest day, 2026-10-15, expires at 2026-10-30 00:00.'));
    const toggle = screen.getByRole('button', { name: 'Show the day files' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(screen.getByRole('button', { name: 'Hide the day files' })).toHaveAttribute('aria-expanded', 'true');
    expect(within(screen.getByRole('table', { name: 'Log files' })).getAllByRole('row')).toHaveLength(LOG_FILES_SHOWN + 1);
    fireEvent.click(screen.getByRole('button', { name: 'Hide the day files' }));
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('stacks each day on a phone, as the other tables do, with nothing cut off at the side', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      matches: query === '(max-width: 767px)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    render(<LogFilesCard files={days(10)} />);
    openList();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    const list = screen.getByRole('list', { name: 'Log files' });
    const items = within(list).getAllByRole('listitem');
    expect(items).toHaveLength(LOG_FILES_SHOWN);
    expect(items[0]).toHaveTextContent('2026-11-13');
    expect(within(items[0]).getByText('open')).toBeInTheDocument();
    expect(items[0]).toHaveTextContent('Logs: 1,000');
    expect(items[0]).toHaveTextContent('Size: 2 MB');
    await waitFor(() => expect(items[0]).toHaveTextContent('Expires: 2026-11-28 00:00'));
    fireEvent.click(screen.getByRole('button', { name: 'Show all 10' }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(10);
  });

  it('is not drawn without day files', () => {
    const { container } = render(<LogFilesCard files={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe('dbSplitLabel', () => {
  const base: StorageMetricsResponse = makeStorageMetricsResponse({ db_size_bytes: 0, disk_free_bytes: 0, disk_total_bytes: 0, history: [] });

  it('splits the database size into logs.db and the day files', () => {
    const metrics = { ...base, main_db_size_bytes: 18 * 1024 ** 2, day_files_size_bytes: 4 * 1024 ** 3, log_files: days(14) };
    expect(dbSplitLabel(metrics)).toBe('logs.db 18 MB + 14 day files 4 GB');
    expect(dbSplitLabel({ ...metrics, log_files: days(1) })).toBe('logs.db 18 MB + 1 day file 4 GB');
  });

  it('names the files as before when there are no day files yet', () => {
    expect(dbSplitLabel(base)).toBe('logs.db + WAL + SHM');
  });
});

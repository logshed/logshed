import type React from 'react';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { StorageInsights } from '../components/storage/StorageInsights.tsx';
import * as systemApi from '../api/system.ts';
import * as settingsApi from '../api/settings.ts';
import { makeStorageInsights, makeSystemSettings } from './apiFixtures.ts';
import { NO_APP_NAME, parseFiltersFromUrl } from '../utils/filters.ts';

// ResponsiveContainer measures nothing in jsdom: give each chart its real height so its bars render
vi.mock('recharts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('recharts')>();
  const { cloneElement } = await import('react');
  const mocked = {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactElement<any> }) => cloneElement(children, { width: 800, height: 224 }),
  };
  return { ...mocked, default: mocked };
});

/** Each drawn part's height in px, per series (worst severity, or first rule, first); a part of 0 is not drawn. */
const partHeights = (card: HTMLElement) =>
  [...card.querySelectorAll('.recharts-bar')].map((bar) =>
    [...bar.querySelectorAll('.recharts-bar-rectangle path')].map((p) => Number(p.getAttribute('height'))).filter((h) => h > 0));

const D1 = '2026-03-27';
const D2 = '2026-03-28';

const FIGURES = makeStorageInsights({
  timezone: 'UTC',
  days: [
    { day: D1, by_severity: [0, 0, 1, 2, 3, 4, 5, 6] },
    { day: D2, by_severity: [0, 0, 0, 0, 0, 0, 10, 0] },
  ],
  day_files: [
    { day: D1, state: 'sealed', logs: 21, size_bytes: 2 * 1024 * 1024 },
    { day: D2, state: 'open', logs: 10, size_bytes: 1024 * 1024 },
  ],
  hosts: { names: ['nas', 'pve'], days: [{ day: D1, counts: [15, 4], other: 2 }, { day: D2, counts: [10, 0], other: 0 }] },
  apps: { names: ['kernel'], days: [{ day: D1, counts: [21], other: 0 }, { day: D2, counts: [10], other: 0 }] },
  host_problems: { names: ['nas'], days: [{ day: D1, errors: [3], warnings: [3] }, { day: D2, errors: [0], warnings: [0] }] },
  busy_hours: Array.from({ length: 7 }, (_v, d) => Array.from({ length: 24 }, (_h, h) => (d === 1 && h === 3 ? 9 : 1))),
  drops: { rules: [{ id: 4, name: 'Health checks' }], days: [{ day: D1, counts: [120], other: 0 }, { day: D2, counts: [30], other: 0 }] },
});

describe('StorageInsights', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({ server_timezone: 'UTC' }));
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue({
      as_of: '2026-03-28T12:00:00+00:00',
      since: '2026-03-27T13:00:00+00:00',
      total: 10,
      hosts: [{ name: 'nas', count: 10 }],
      apps: [{ name: 'kernel', count: 10 }],
    });
  });

  it('starts with the last 24 hours\' top sources, above the per-day charts', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const perDay = await screen.findByTestId('insights-logs-per-day');
    const topSources = await screen.findByText(/Top Sources/);
    expect(topSources.compareDocumentPosition(perDay) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('lines the Other count up with the counts above it, behind a hidden copy of the drop rule button', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-top-hosts');
    const spacer = within(card).getByTestId('other-spacer');
    expect(spacer).toHaveClass('invisible');
    expect(spacer).toHaveAttribute('aria-hidden', 'true');
    expect(spacer.querySelectorAll('button')).toHaveLength(1);
    // Hidden from keyboards too: Other has a Filter in Console button but no drop rule
    expect(within(card).getAllByRole('button', { name: /Show the logs of/ })).toHaveLength(3);
    expect(within(card).getAllByRole('button', { name: /Create a drop rule/ })).toHaveLength(2);
  });

  it('filters the Console by Other: every host but the named ones, over All time', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-top-hosts');
    fireEvent.click(within(card).getByRole('button', { name: 'Show the logs of every other host in the Console' }));
    expect(window.location.search).toBe(`?not_source=${encodeURIComponent('nas,pve')}`);
  });

  it('filters the Console by logs without an app name, apart from an app called unknown, but makes no drop rule for them', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue({
      ...FIGURES,
      apps: { names: [NO_APP_NAME, 'unknown'], days: [{ day: D1, counts: [12, 6], other: 3 }, { day: D2, counts: [10, 0], other: 0 }] },
    });
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-top-apps');
    expect(within(card).queryByRole('button', { name: `Create a drop rule for ${NO_APP_NAME}` })).not.toBeInTheDocument();
    expect(within(card).getByTestId('no-app-spacer')).toHaveClass('invisible');
    expect(within(card).getByRole('button', { name: 'Create a drop rule for unknown' })).toBeInTheDocument();

    fireEvent.click(within(card).getByRole('button', { name: `Show the logs of ${NO_APP_NAME} in the Console` }));
    expect(window.location.search).toBe(`?${new URLSearchParams({ app: NO_APP_NAME })}`);
    expect(parseFiltersFromUrl().apps).toEqual([NO_APP_NAME]);

    fireEvent.click(within(card).getByRole('button', { name: 'Show the logs of every other app in the Console' }));
    expect(window.location.search).toBe(`?${new URLSearchParams({ not_app: `${NO_APP_NAME},unknown` })}`);
    expect(parseFiltersFromUrl().exclude_apps).toEqual([NO_APP_NAME, 'unknown']);
  });

  it('shows a card per chart with its summary', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);

    expect(await screen.findByTestId('insights-logs-per-day')).toHaveTextContent('31 logs over 2 days');
    expect(screen.getByTestId('insights-disk-per-day')).toHaveTextContent('3 MB in 2 day files');
    expect(screen.getByTestId('insights-busy-hours')).toHaveTextContent('Busiest: Tuesday 03:00');
    expect(screen.getByTestId('insights-drops')).toHaveTextContent('150 logs dropped');
    expect(screen.getByText(/Figures below as of 12:00 \(UTC\)/)).toBeInTheDocument();
  });

  it('says how many logs dated before the first day are left out', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue({ ...FIGURES, earlier_logs: 3 });
    render(<StorageInsights />);
    expect(await screen.findByTestId('insights-earlier-logs')).toHaveTextContent(
      'Not shown: 3 logs dated before 27 Mar, from a sender whose clock was wrong.'
    );
  });

  it('gives each chart its figures as a table, closed until asked for', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-logs-per-day');
    expect(within(card).queryByRole('table')).toBeNull();

    fireEvent.click(within(card).getByRole('button', { name: 'Show the figures' }));

    const table = within(card).getByRole('table', { name: 'Logs per day by severity' });
    const row = within(table).getByRole('row', { name: /27 Mar/ });
    // Error and worse (2 + 1 + 1... severities 0 to 3), Warning, Notice and info, Debug, Total
    expect(within(row).getAllByRole('cell').map((c) => c.textContent)).toEqual(['3', '3', '9', '6', '21', 'Open 27 Mar']);
    expect(within(row).getByRole('link', { name: 'Open 27 Mar' })).toHaveAttribute(
      'href',
      `/?time=${encodeURIComponent('2026-03-27T00:00:00.000Z')}&to=${encodeURIComponent('2026-03-28T00:00:00.000Z')}`
    );
    // Every chart has one
    expect(screen.getAllByRole('button', { name: 'Show the figures' })).toHaveLength(6);
  });

  it("shows an hour's count when a heat map cell is pointed at or tapped", async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const readout = await screen.findByTestId('heat-readout');
    expect(readout).toHaveTextContent('Point at or tap an hour for its count.');

    fireEvent.pointerDown(screen.getByTestId('heat-cell-1-3'), { pointerType: 'touch' });
    expect(readout).toHaveTextContent('Tuesday 03:00 to 04:00: 9 logs');
    fireEvent.pointerEnter(screen.getByTestId('heat-cell-6-23'), { pointerType: 'mouse' });
    expect(readout).toHaveTextContent('Sunday 23:00 to 00:00: 1 log');
    fireEvent.pointerLeave(screen.getByTestId('insights-heat-map'), { pointerType: 'mouse' });
    expect(readout).toHaveTextContent('Point at or tap an hour for its count.');
  });

  it('opens a day in the Console in place', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    const popstate = vi.fn();
    window.addEventListener('popstate', popstate);
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-logs-per-day');
    fireEvent.click(within(card).getByRole('button', { name: 'Show the figures' }));

    fireEvent.click(within(card).getByRole('link', { name: 'Open 28 Mar' }));
    window.removeEventListener('popstate', popstate);

    expect(window.location.search).toBe(`?time=${encodeURIComponent('2026-03-28T00:00:00.000Z')}&to=${encodeURIComponent('2026-03-29T00:00:00.000Z')}`);
    expect(popstate).toHaveBeenCalled();
  });

  it('filters the Console by a top host over All time, which the chart counts', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-top-hosts');
    fireEvent.click(within(card).getByRole('button', { name: 'Show the logs of nas in the Console' }));
    expect(window.location.search).toBe('?source=nas');
  });

  it('makes a drop rule from a top host', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(FIGURES);
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-top-hosts');
    expect(within(card).getByRole('list', { name: 'Top hosts' })).toHaveTextContent('nas25');

    fireEvent.click(within(card).getByRole('button', { name: 'Create a drop rule for pve' }));

    expect(await screen.findByText('Create Ingestion Drop Rule')).toBeInTheDocument();
    expect(await screen.findByDisplayValue('Drop pve')).toBeInTheDocument();
  });

  it('draws a severity with any logs at least 5 px tall, and one with none not at all', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue({
      ...FIGURES,
      days: [{ day: D1, by_severity: [0, 0, 0, 1, 0, 0, 25000, 0] }, { day: D2, by_severity: [0, 0, 0, 0, 0, 0, 20000, 0] }],
    });
    render(<StorageInsights />);
    const card = await screen.findByTestId('insights-logs-per-day');
    const [error, warning, info, debug] = partHeights(card);
    expect(error).toHaveLength(1);
    expect(error[0]).toBeGreaterThanOrEqual(4.99);
    expect([warning, debug]).toEqual([[], []]);
    expect(info[0] / info[1]).toBeCloseTo(25000 / 20000, 2);

    expect(card).toHaveTextContent('45,001 logs over 2 days');
    fireEvent.click(within(card).getByRole('button', { name: 'Show the figures' }));
    const row = within(card).getByRole('row', { name: /27 Mar/ });
    expect(within(row).getAllByRole('cell').map((c) => c.textContent)).toEqual(['1', '0', '25,000', '0', '25,001', 'Open 27 Mar']);

    // A press on the small part opens its day
    fireEvent.click(card.querySelector('.recharts-bar .recharts-bar-rectangle')!);
    expect(new URLSearchParams(window.location.search).get('time')).toBe('2026-03-27T00:00:00.000Z');
  });

  it('draws a drop rule that dropped a few logs beside one that dropped many', async () => {
    vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue({
      ...FIGURES,
      drops: { rules: [{ id: 4, name: 'Busy' }, { id: 5, name: 'Quiet' }], days: [{ day: D1, counts: [90000, 2], other: 1 }, { day: D2, counts: [30, 0], other: 0 }] },
    });
    render(<StorageInsights />);
    const [busy, quiet, other] = partHeights(await screen.findByTestId('insights-drops'));
    expect(busy).toHaveLength(2);
    for (const part of [...busy, ...quiet, ...other]) expect(part).toBeGreaterThanOrEqual(4.99);
    expect([quiet.length, other.length]).toEqual([1, 1]);
  });

  it('says when nothing is stored, nothing was dropped or the figures failed', async () => {
    const spy = vi.spyOn(systemApi, 'fetchStorageInsights').mockResolvedValue(makeStorageInsights());
    const { unmount } = render(<StorageInsights />);
    expect(await screen.findByText('No logs stored yet. The charts fill in as logs arrive.')).toBeInTheDocument();
    unmount();

    spy.mockResolvedValue({ ...FIGURES, drops: { rules: [], days: [] }, host_problems: { names: [], days: [] } });
    const second = render(<StorageInsights />);
    expect(await screen.findByText(/No drops counted per day yet\. Counting started with LogShed 2\.0\.0/)).toBeInTheDocument();
    expect(screen.getByText('No errors or warnings stored.')).toBeInTheDocument();
    second.unmount();

    spy.mockRejectedValue(new Error('Server error'));
    render(<StorageInsights />);
    expect(await screen.findByRole('alert')).toHaveTextContent('The insights could not be loaded: Server error');
  });
});

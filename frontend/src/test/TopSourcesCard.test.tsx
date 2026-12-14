import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TopSourcesCard } from '../components/storage/TopSourcesCard.tsx';
import * as systemApi from '../api/system.ts';
import * as settingsApi from '../api/settings.ts';
import { TopSources } from '../types.ts';
import { makeSystemSettings } from './apiFixtures.ts';
import { NO_APP_NAME } from '../utils/filters.ts';
import { helpText } from './tooltipQueries.ts';

const FIGURES: TopSources = {
  as_of: '2026-11-15T12:05:00+00:00',
  since: '2026-11-14T13:00:00+00:00',
  total: 20_000,
  hosts: [
    { name: 'truenas', count: 15_000 },
    { name: 'pve-node1', count: 150 },
  ],
  apps: [{ name: 'nginx', count: 9_000 }],
};

describe('Top sources card', () => {
  beforeEach(() => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({ server_timezone: 'UTC' }));
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState(null, '', '/');
  });

  it('lists the top hosts and apps with their counts and share of all logs', async () => {
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue(FIGURES);
    render(<TopSourcesCard />);

    const hosts = await screen.findByRole('list', { name: 'Hosts' });
    const [truenas, pve] = within(hosts).getAllByRole('listitem');
    expect(within(truenas).getByText('truenas')).toBeInTheDocument();
    expect(within(truenas).getByText((15_000).toLocaleString())).toBeInTheDocument();
    expect(within(truenas).getByText('75%')).toBeInTheDocument();
    expect(within(pve).getByText('0.8%')).toBeInTheDocument();
    expect(within(screen.getByRole('list', { name: 'Apps' })).getByText('45%')).toBeInTheDocument();
    expect(screen.getByText('20,000 logs since 14 Nov 13:00 (whole hours)')).toBeInTheDocument();
    expect(helpText('Top Sources (Last 24h)')).toBe(
      "The hosts and apps that sent the most logs, counted by each log's own time in whole hours, from the start of the hour 23 hours ago up to now. Updated every 5 minutes, last at 12:05."
    );
  });

  it('gives the window start and the update time on the server clock', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({ server_timezone: 'Asia/Tokyo' }));
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue(FIGURES);
    render(<TopSourcesCard />);
    expect(await screen.findByText('20,000 logs since 14 Nov 22:00 (whole hours)')).toBeInTheDocument();
    expect(helpText('Top Sources (Last 24h)')).toMatch(/, last at 21:05\.$/);
  });

  it('Filter in Console opens the Console on that host over the Last 24h, a time its dropdown names', async () => {
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue(FIGURES);
    const popstate = vi.fn();
    window.addEventListener('popstate', popstate);
    render(<TopSourcesCard />);

    fireEvent.click(await screen.findByRole('button', { name: 'Show the logs of truenas in the Console' }));
    window.removeEventListener('popstate', popstate);

    expect(window.location.pathname + window.location.search).toBe('/?source=truenas&time=24h');
    expect(popstate).toHaveBeenCalled();
  });

  it('Create Drop Rule opens the drop rule dialog for that app', async () => {
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue(FIGURES);
    render(<TopSourcesCard />);

    fireEvent.click(await screen.findByRole('button', { name: 'Create a drop rule for nginx' }));

    expect(await screen.findByText('Create Ingestion Drop Rule')).toBeInTheDocument();
    expect(await screen.findByDisplayValue('Drop nginx Chatter')).toBeInTheDocument();
  });

  it('filters the Console by logs without an app name, but makes no drop rule for them', async () => {
    vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue({ ...FIGURES, apps: [{ name: NO_APP_NAME, count: 300 }, { name: 'unknown', count: 20 }] });
    render(<TopSourcesCard />);

    await screen.findByRole('button', { name: `Show the logs of ${NO_APP_NAME} in the Console` });
    expect(screen.queryByRole('button', { name: `Create a drop rule for ${NO_APP_NAME}` })).not.toBeInTheDocument();
    expect(screen.getByTestId('no-app-spacer')).toHaveClass('invisible');
    expect(screen.getByRole('button', { name: 'Create a drop rule for unknown' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: `Show the logs of ${NO_APP_NAME} in the Console` }));
    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toEqual({ app: NO_APP_NAME, time: '24h' });
  });

  it('says when the server has not worked the figures out yet, or no logs arrived', async () => {
    const spy = vi.spyOn(systemApi, 'fetchTopSources').mockResolvedValue({ as_of: null, since: null, total: 0, hosts: [], apps: [] });
    const { unmount } = render(<TopSourcesCard />);
    expect(await screen.findByText(/working out the figures/)).toBeInTheDocument();
    unmount();

    spy.mockResolvedValue({ ...FIGURES, total: 0, hosts: [], apps: [] });
    render(<TopSourcesCard />);
    expect(await screen.findByText('No logs in the last 24 hours.')).toBeInTheDocument();
  });
});

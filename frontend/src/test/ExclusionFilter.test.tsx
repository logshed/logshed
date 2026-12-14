// Hosts and apps left out (Storage Insights' Other row): the Console's URL hand-off, its requests and its Reset.
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import * as logsApi from '../api/logs.ts';
import * as patternsApi from '../api/patterns.ts';
import { MockEventSource, setupStreamMocks } from './liveLogStreamSetup.tsx';
import { getByTooltip } from './tooltipQueries.ts';

vi.mock('@tanstack/react-virtual', async () => (await import('./liveLogStreamVirtualizer.ts')).virtualizerMock);

describe('Console with hosts and apps left out', () => {
  const { renderStream } = setupStreamMocks();

  it('opens from not_source and not_app, asks the list and the live stream without them, and Reset clears them', async () => {
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue({
      sources: ['homelab-host', 'nas', 'pve'], apps: ['nginx', 'kernel'],
      host_to_apps: { 'homelab-host': ['nginx'], nas: ['kernel'], pve: ['kernel'] },
      app_to_hosts: { nginx: ['homelab-host'], kernel: ['nas', 'pve'] },
    } as any);
    window.history.replaceState(null, '', '/?not_source=nas,pve&not_app=kernel');
    renderStream();

    const left = expect.objectContaining({ exclude_sources: ['nas', 'pve'], exclude_apps: ['kernel'] });
    await waitFor(() => expect(logsApi.fetchLogs).toHaveBeenCalledWith(left, expect.anything()));
    const stream = new URL(MockEventSource.instances[MockEventSource.instances.length - 1].url, 'http://x');
    expect(stream.searchParams.get('exclude_source')).toBe('nas,pve');
    expect(stream.searchParams.get('exclude_app')).toBe('kernel');
    // Left-out hosts and apps are not offered as quick filters
    const chips = (id: string) => screen.getAllByTestId(id).map((c) => c.textContent);
    await waitFor(() => expect(chips('quick-filter-host')).toContain('homelab-host'));
    expect(chips('quick-filter-host')).not.toContain('nas');
    expect(chips('quick-filter-host')).not.toContain('pve');
    expect(chips('quick-filter-app')).toContain('nginx');
    expect(chips('quick-filter-app')).not.toContain('kernel');
    expect(screen.getAllByTestId('exclusion-filter-pill').map((p) => p.textContent)).toEqual(['Not: nas, pve', 'Not: kernel']);

    fireEvent.click(getByTooltip(document.body, 'Reset all active filters'));
    await waitFor(() => expect(screen.queryAllByTestId('exclusion-filter-pill')).toHaveLength(0));
    expect(window.location.search).toBe('');
  });

  it('sends the left-out hosts and apps with each request the Console makes', async () => {
    // The real API client, not the Console's mocked list
    vi.restoreAllMocks();
    const fetchMock = vi.fn().mockImplementation(async () => new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);
    try {
      const filters = { exclude_sources: ['nas', 'pve'], exclude_apps: ['kernel'] };
      const urlOf = (i: number) => new URL(String(fetchMock.mock.calls[i][0]), 'http://x');
      await logsApi.fetchLogs(filters);
      await logsApi.fetchLogHistogram(filters);
      await patternsApi.fetchPatterns(filters);
      for (const i of [0, 1, 2]) {
        expect(urlOf(i).searchParams.get('exclude_source')).toBe('nas,pve');
        expect(urlOf(i).searchParams.get('exclude_app')).toBe('kernel');
      }
      await logsApi.downloadLogs({ format: 'csv', maskSecrets: false, filters });
      expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toEqual({
        format: 'csv', mask_secrets: false, exclude_sources: ['nas', 'pve'], exclude_apps: ['kernel'],
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

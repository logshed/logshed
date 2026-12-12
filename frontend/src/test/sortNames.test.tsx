import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi, afterEach } from 'vitest';
import { useRef } from 'react';
import { compareNames, sortNames } from '../utils/sortNames.ts';
import { targetChannelOptions } from '../utils/targetChannel.ts';
import { useLogFacets } from '../components/logs/useLogFacets.ts';
import { DailyDigestCard } from '../components/settings/DailyDigestCard.tsx';
import * as logsApi from '../api/logs.ts';
import { makeLogEntry, makeNotificationChannel } from './apiFixtures.ts';

describe('case-insensitive alphabetical sorting for dropdowns and pickers', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('sorts mixed-case names alphabetically with deterministic case tie-breaking', () => {
    expect(sortNames(['Plex', 'adguard', 'Zabbix', 'HomeAssistant', 'nginx', 'plex'])).toEqual([
      'adguard',
      'HomeAssistant',
      'nginx',
      'Plex',
      'plex',
      'Zabbix',
    ]);
    expect(compareNames('Plex', 'plex')).toBeLessThan(0);
    expect(compareNames('plex', 'Plex')).toBeGreaterThan(0);
  });

  it('keeps useLogFacets hosts and apps sorted case-insensitively across API load and live logs', async () => {
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue({
      sources: ['Plex', 'adguard', 'Zabbix', 'HomeAssistant', 'nginx'],
      apps: ['Zabbix', 'adguard', 'Plex', 'HomeAssistant', 'nginx'],
      host_to_apps: { Plex: ['Zabbix', 'adguard'] },
      app_to_hosts: { adguard: ['Zabbix', 'adguard'] },
      source_app_mapping: { Plex: ['Zabbix', 'adguard'] },
      truncated: false,
      limit: 500,
      former_docker_aliases: [],
      self_reported_sources: {},
    });

    const { result } = renderHook(() => {
      const aliasesRef = useRef<Record<string, string>>({});
      const dockerAliasesRef = useRef<Set<string>>(new Set());
      return useLogFacets({
        aliases: {},
        aliasesRef,
        dockerAliasesRef,
        activeHosts: [],
        activeApps: [],
        onLoaded: vi.fn(),
      });
    });

    await waitFor(() => {
      expect(result.current.allAvailableSources).toEqual([
        'adguard',
        'HomeAssistant',
        'nginx',
        'Plex',
        'Zabbix',
      ]);
    });
    expect(result.current.allAvailableApps).toEqual([
      'adguard',
      'HomeAssistant',
      'nginx',
      'Plex',
      'Zabbix',
    ]);

    act(() => {
      result.current.addLogs([
        makeLogEntry({ id: 99, source_alias: 'BetaHost', app_name: 'BetaApp', source_ip: '10.0.0.99' }),
      ]);
    });

    await waitFor(() => {
      expect(result.current.allAvailableSources).toEqual([
        'adguard',
        'BetaHost',
        'HomeAssistant',
        'nginx',
        'Plex',
        'Zabbix',
      ]);
    });
    expect(result.current.allAvailableApps).toEqual([
      'adguard',
      'BetaApp',
      'HomeAssistant',
      'nginx',
      'Plex',
      'Zabbix',
    ]);
  });

  it('sorts notification channels alphabetically while keeping All Enabled first and None last', () => {
    const channels = [
      makeNotificationChannel({ id: 1, name: 'Slack', is_enabled: true }),
      makeNotificationChannel({ id: 2, name: 'discord', is_enabled: true }),
      makeNotificationChannel({ id: 3, name: 'Pushover', is_enabled: false }),
    ];
    expect(targetChannelOptions(channels)).toEqual([
      { value: '', label: 'All Enabled Channels' },
      { value: '2', label: 'discord' },
      { value: '3', label: 'Pushover (Disabled)' },
      { value: '1', label: 'Slack' },
      { value: 'none', label: 'None (History only)' },
    ]);
  });

  it('sorts DailyDigestCard target channels alphabetically regardless of case', () => {
    const channels = [
      makeNotificationChannel({ id: 1, name: 'Slack', is_enabled: true }),
      makeNotificationChannel({ id: 2, name: 'discord', is_enabled: true }),
      makeNotificationChannel({ id: 3, name: 'Pushover', is_enabled: false }),
    ];
    render(
      <DailyDigestCard
        settings={null}
        channels={channels}
        digestEnabled={true}
        onDigestEnabledChange={vi.fn()}
        digestChannelId={null}
        onDigestChannelIdChange={vi.fn()}
        digestScheduleTime="09:00"
        onDigestScheduleTimeChange={vi.fn()}
        isSavingSettings={false}
        onSubmit={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /Target Channel/i }));
    const optionTexts = screen.getAllByRole('option').map((el) => el.textContent?.trim());
    expect(optionTexts).toEqual([
      'All Enabled Channels',
      'Channel: discord',
      'Channel: Pushover (Disabled)',
      'Channel: Slack',
    ]);
  });
});

import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { LogDetailModal } from '../components/logs/LogDetailModal.tsx';
import { LogEntry } from '../types.ts';
import * as logsApi from '../api/logs.ts';
import * as severityRulesApi from '../api/severityRules.ts';
import { chooseCreateRule } from './createRuleMenu.ts';
import * as clipboardModule from '../utils/clipboard.ts';
import { makeDockerEndpoint, makeLogContextResponse } from './apiFixtures.ts';
import { getByTooltip, tooltipOf } from './tooltipQueries.ts';

// Matches the element whose whole text is `text`, even when it is split over child elements
const fullText = (text: string) => (_: string, el: Element | null) =>
  el?.textContent === text && [...(el?.children ?? [])].every((child) => child.textContent !== text);

describe('LogDetailModal Component (Items #8, #9, #11)', () => {
  const sampleLog: LogEntry = {
    id: 100,
    timestamp: '2026-08-29T14:30:00.000Z',
    received_at: '2026-08-29T14:30:00.100Z',
    source_ip: '192.168.1.50',
    source_alias: 'proxmox-01',
    app_name: 'pveproxy',
    facility: 1,
    severity: 3,
    message: 'connection failed: 500 internal server error',
    raw: '<11>1 2026-08-29T14:30:00.000Z proxmox-01 pveproxy 1234 - - connection failed: 500 internal server error',
  };

  const contextLogs: LogEntry[] = [
    {
      id: 98,
      timestamp: '2026-08-29T14:29:50.000Z',
      received_at: '2026-08-29T14:29:50.100Z',
      source_ip: '192.168.1.50',
      source_alias: 'proxmox-01',
      app_name: 'corosync',
      facility: 1,
      severity: 6,
      message: 'totem message transmission token received',
      raw: 'raw corosync',
    },
    {
      id: 99,
      timestamp: '2026-08-29T14:29:55.000Z',
      received_at: '2026-08-29T14:29:55.100Z',
      source_ip: '192.168.1.50',
      source_alias: 'proxmox-01',
      app_name: 'pveproxy',
      facility: 1,
      severity: 4,
      message: 'worker connecting to cluster daemon',
      raw: 'raw pveproxy 1',
    },
    sampleLog,
    {
      id: 101,
      timestamp: '2026-08-29T14:30:05.000Z',
      received_at: '2026-08-29T14:30:05.100Z',
      source_ip: '192.168.1.50',
      source_alias: 'proxmox-01',
      app_name: 'pvedaemon',
      facility: 1,
      severity: 3,
      message: 'task worker died with error code 1',
      raw: 'raw pvedaemon',
    },
  ];

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('shows the severity a line was sent with when a severity rule changed it', () => {
    const { rerender } = render(
      <LogDetailModal log={{ ...sampleLog, severity: 6, sent_severity: 1 }} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />
    );
    expect(screen.getByTestId('sent-severity')).toHaveTextContent('Sent as Alert (1)');
    rerender(<LogDetailModal log={sampleLog} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
    expect(screen.queryByTestId('sent-severity')).not.toBeInTheDocument();
  });

  it('renders "Modify Host Alias" when isHostAliased is true', () => {
    const handleAddAlias = vi.fn();
    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={handleAddAlias}
        isHostAliased={true}
      />
    );

    const modifyBtn = screen.getByRole('button', { name: /Modify Host Alias/i });
    expect(modifyBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Add Host Alias$/i })).toBeNull();

    fireEvent.click(modifyBtn);
    expect(handleAddAlias).toHaveBeenCalledWith('192.168.1.50');
  });

  it('labels each timestamp with the UTC offset in force at that moment', () => {
    // Logged at 00:59:59 UTC (still BST), received at 01:00:01 UTC (after UK clocks went back)
    const acrossChange: LogEntry = {
      ...sampleLog,
      timestamp: '2026-10-25T00:59:59.000Z',
      received_at: '2026-10-25T01:00:01.000Z',
    };
    render(
      <LogDetailModal
        log={acrossChange}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        timeZone="Europe/London"
      />
    );

    expect(screen.getByText('Timestamp (UTC+01:00)')).toBeInTheDocument();
    expect(screen.getByText(fullText('2026-10-25 01:59:59.000'))).toBeInTheDocument();
    expect(screen.getByText('Received At (UTC+00:00)')).toBeInTheDocument();
    expect(screen.getByText(fullText('2026-10-25 01:00:01.000'))).toBeInTheDocument();
  });

  it('wraps a timestamp only between its date and time, and gives the time cards the wider columns', () => {
    render(<LogDetailModal log={sampleLog} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} timeZone="UTC" />);
    for (const text of ['2026-08-29 14:30:00.000', '2026-08-29 14:30:00.100', 'UTC: 2026-08-29T14:30:00.000Z', 'UTC: 2026-08-29T14:30:00.100Z']) {
      const value = screen.getByText(fullText(text));
      expect(value.className).not.toContain('break-all');
      // Each part is unbreakable, with a break opportunity only between parts
      const parts = [...value.querySelectorAll('span')];
      expect(parts.length).toBeGreaterThan(1);
      for (const part of parts) expect(part.className).toContain('whitespace-nowrap');
      expect(parts.map((part) => part.textContent).join('')).toBe(text);
      expect(value.querySelectorAll('wbr')).toHaveLength(parts.length - 1);
      expect(parts.some((part) => /^\d\d:\d\d:\d\d\.\d{3}Z?$/.test(part.textContent ?? ''))).toBe(true);
    }
    const grid = screen.getByText('Facility').closest('.grid')!;
    expect(grid.className).toContain('md:grid-cols-[2fr_2fr_1fr_1fr]');
  });

  it('copies the shown message and the raw record', async () => {
    const copySpy = vi.spyOn(clipboardModule, 'copyToClipboard').mockResolvedValue(true);
    render(<LogDetailModal log={sampleLog} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);

    await act(async () => {
      fireEvent.click(getByTooltip(document.body, 'Copy message payload'));
    });
    expect(copySpy).toHaveBeenLastCalledWith('connection failed: 500 internal server error');
    expect(getByTooltip(document.body, 'Copy message payload')).toHaveTextContent('Copied');

    await act(async () => {
      fireEvent.click(getByTooltip(document.body, 'Copy raw log record'));
    });
    expect(copySpy).toHaveBeenLastCalledWith(sampleLog.raw);
  });

  it('renders "Add Host Alias" when isHostAliased is false', () => {
    const unaliasedLog: LogEntry = {
      ...sampleLog,
      source_alias: '192.168.1.50',
    };
    const handleAddAlias = vi.fn();
    render(
      <LogDetailModal
        log={unaliasedLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={handleAddAlias}
        isHostAliased={false}
      />
    );

    const addBtn = screen.getByRole('button', { name: /Add Host Alias/i });
    expect(addBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Modify Host Alias/i })).toBeNull();

    fireEvent.click(addBtn);
    expect(handleAddAlias).toHaveBeenCalledWith('192.168.1.50');
  });

  it('automatically infers "Modify Host Alias" when log has source_alias different from source_ip', () => {
    const handleAddAlias = vi.fn();
    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={handleAddAlias}
      />
    );

    const modifyBtn = screen.getByRole('button', { name: /Modify Host Alias/i });
    expect(modifyBtn).toBeInTheDocument();
  });

  it('loads surrounding context and calls fetchLogContext with same_app=false by default', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({
      target_id: sampleLog.id,
      logs: contextLogs,
    }));

    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        isHostAliased={true}
      />
    );

    const loadContextBtn = screen.getByRole('button', { name: /Load Surrounding Context/i });
    fireEvent.click(loadContextBtn);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(100, 10, false);
    });

    // The rows render after the response resolves, which can be later than the call on a slow runner
    expect(await screen.findByText(/totem message transmission token received/i)).toBeInTheDocument();
    expect(screen.getByText(/task worker died with error code 1/i)).toBeInTheDocument();
  });

  it('toggling "Same App Only" reloads context with same_app=true', async () => {
    const fetchSpy = vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({
      target_id: sampleLog.id,
      logs: contextLogs.filter((l) => l.app_name === 'pveproxy'),
    }));

    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        isHostAliased={true}
      />
    );

    // Open context inspector
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(100, 10, false);
    });

    // Toggle same app checkbox
    const sameAppCheckbox = screen.getByRole('checkbox', { name: /Same App Only/i });
    expect(sameAppCheckbox).not.toBeChecked();

    fireEvent.click(sameAppCheckbox);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(100, 10, true);
    });
  });

  it('renders "Inspect Target + Context (N logs)" and transfers logs to AI analysis', async () => {
    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({
      target_id: sampleLog.id,
      logs: contextLogs,
    }));

    const handleInspectWithContext = vi.fn();
    const handleClose = vi.fn();

    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={handleClose}
        onExplainWithAi={vi.fn()}
        onInspectWithContext={handleInspectWithContext}
        aiEnabled={true}
        isHostAliased={true}
      />
    );

    // Open context inspector
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

    // Wait for context logs to load and the action button to appear
    const inspectContextBtn = await screen.findByRole('button', {
      name: /Inspect Target \+ Context \(4 logs\)/i,
    });
    expect(inspectContextBtn).toBeInTheDocument();
    expect(tooltipOf(inspectContextBtn)).toBe('Add Context to AI Analysis');

    // Clicking it transfers all 4 logs (sorted chronologically); the AI dialog opens over the drawer, which stays
    fireEvent.click(inspectContextBtn);

    expect(handleInspectWithContext).toHaveBeenCalledTimes(1);
    const transferredLogs = handleInspectWithContext.mock.calls[0][0];
    expect(transferredLogs).toHaveLength(4);
    expect(transferredLogs.map((l: LogEntry) => l.id)).toEqual([98, 99, 100, 101]);
    expect(handleClose).not.toHaveBeenCalled();
  });

  it('filters out any logs not matching the target host to enforce single-host constraint', async () => {
    const mixedHostLogs: LogEntry[] = [
      ...contextLogs,
      {
        id: 102,
        timestamp: '2026-08-29T14:30:10.000Z',
        received_at: '2026-08-29T14:30:10.100Z',
        source_ip: '192.168.1.99',
        source_alias: 'other-host',
        app_name: 'nginx',
        facility: 1,
        severity: 3,
        message: 'disparate host log',
        raw: 'raw other host',
      },
    ];

    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({
      target_id: sampleLog.id,
      logs: mixedHostLogs,
    }));

    const handleInspectWithContext = vi.fn();

    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onInspectWithContext={handleInspectWithContext}
        aiEnabled={true}
        isHostAliased={true}
      />
    );

    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

    const inspectContextBtn = await screen.findByRole('button', {
      name: /Inspect Target \+ Context \(4 logs\)/i,
    });

    fireEvent.click(inspectContextBtn);

    expect(handleInspectWithContext).toHaveBeenCalledTimes(1);
    const transferredLogs = handleInspectWithContext.mock.calls[0][0];
    // other-host (id 102) was strictly excluded
    expect(transferredLogs).toHaveLength(4);
    expect(transferredLogs.every((l: LogEntry) => l.source_alias === 'proxmox-01')).toBe(true);
  });

  it('offers a drop rule from Create Rule from Log and passes the log to the handler', () => {
    const handleCreateDropRule = vi.fn();

    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onCreateDropRule={handleCreateDropRule}
      />
    );

    chooseCreateRule('Drop Rule');
    expect(handleCreateDropRule).toHaveBeenCalledWith(sampleLog);
  });

  it('renders Newer and Older log buttons and triggers navigation callbacks', () => {
    const handlePrevious = vi.fn();
    const handleNext = vi.fn();

    const { rerender } = render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onNavigateNewer={handlePrevious}
        onNavigateOlder={handleNext}
        hasNewerLog={true}
        hasOlderLog={true}
      />
    );

    const prevBtn = screen.getByRole('button', { name: /Newer log/i });
    const nextBtn = screen.getByRole('button', { name: /Older log/i });

    expect(prevBtn).toBeInTheDocument();
    expect(nextBtn).toBeInTheDocument();
    expect(prevBtn).toBeEnabled();
    expect(nextBtn).toBeEnabled();

    fireEvent.click(prevBtn);
    expect(handlePrevious).toHaveBeenCalledTimes(1);

    fireEvent.click(nextBtn);
    expect(handleNext).toHaveBeenCalledTimes(1);

    // Disable state when boundaries reached
    rerender(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onNavigateNewer={handlePrevious}
        onNavigateOlder={handleNext}
        hasNewerLog={false}
        hasOlderLog={false}
      />
    );

    expect(prevBtn).toBeDisabled();
    expect(nextBtn).toBeDisabled();
  });

  it('renders cleaned message payload and Raw Container Output for Docker logfmt logs', () => {
    const dockerLog: LogEntry = {
      id: 935138,
      timestamp: '2026-10-03T15:56:31.293875+00:00',
      received_at: '2026-10-03T15:56:31.294203+00:00',
      source_ip: 'docker',
      source_alias: 'Docker',
      app_name: 'Paperless-GPT',
      facility: 1,
      severity: 6,
      message: 'time="2026-10-03T15:56:31Z" level=info msg="Successfully refreshed custom fields cache with 0 fields."',
      raw: 'time="2026-10-03T15:56:31Z" level=info msg="Successfully refreshed custom fields cache with 0 fields."',
    };

    render(
      <LogDetailModal
        log={dockerLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
      />
    );

    // Cleaned payload matches Console rows, while Raw Container Output keeps the full logfmt line
    expect(screen.getByRole('region', { name: 'Message text' }).textContent).toBe(
      'Successfully refreshed custom fields cache with 0 fields.'
    );
    expect(screen.getByRole('region', { name: 'Raw Container Output' }).textContent).toBe(dockerLog.raw);
    expect(screen.getByText('Raw Container Output')).toBeInTheDocument();
    expect(screen.queryByText('Raw Syslog Packet')).toBeNull();
  });

  it('labels the raw text by the source kind when the log has one', () => {
    const { rerender } = render(
      <LogDetailModal
        log={{ ...sampleLog, source_kind: 'docker', raw: 'plain container line' }}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
      />
    );
    expect(screen.getByText('Raw Container Output')).toBeInTheDocument();

    // A syslog packet whose priority prefix was not kept is still a syslog packet
    rerender(
      <LogDetailModal
        log={{ ...sampleLog, source_kind: 'syslog', raw: 'no priority prefix' }}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
      />
    );
    expect(screen.getByText('Raw Syslog Packet')).toBeInTheDocument();

    rerender(
      <LogDetailModal
        log={{ ...sampleLog, source_kind: 'ingest', raw: '<13>looks like syslog' }}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
      />
    );
    expect(screen.getByText('Raw Log Record')).toBeInTheDocument();
  });

  it('renders Raw Syslog Packet label for non-Docker logs', () => {
    render(
      <LogDetailModal
        log={sampleLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
      />
    );

    expect(screen.getByText('Raw Syslog Packet')).toBeInTheDocument();
    expect(screen.queryByText('Raw Container Output')).toBeNull();
  });

  it('shows and copies the cleaned message matching Console rows while Raw keeps the leading level', async () => {
    const copySpy = vi.spyOn(clipboardModule, 'copyToClipboard').mockResolvedValue(true);
    const backupLog: LogEntry = {
      ...sampleLog,
      message: 'ERROR: Backup of VM 105 failed: job errors',
      raw: '<11>Nov 26 03:00:12 pve-node1 vzdump[2211]: ERROR: Backup of VM 105 failed: job errors',
    };
    render(<LogDetailModal log={backupLog} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);

    expect(screen.getByRole('region', { name: 'Message text' }).textContent).toBe('Backup of VM 105 failed: job errors');
    expect(screen.getByRole('region', { name: 'Raw Syslog Packet' }).textContent).toBe(backupLog.raw);
    await act(async () => {
      fireEvent.click(getByTooltip(document.body, 'Copy message payload'));
    });
    expect(copySpy).toHaveBeenLastCalledWith('Backup of VM 105 failed: job errors');
  });

  it('cleans uvicorn, Radarr/Sonarr and Overseerr level prefixes while keeping bracketed non-level tags', () => {
    const cases: Array<{ message: string; expected: string }> = [
      {
        message: 'INFO:     127.0.0.1:45078 - "GET /api/healthz HTTP/1.1" 200 OK',
        expected: '127.0.0.1:45078 - "GET /api/healthz HTTP/1.1" 200 OK',
      },
      {
        message: '[Info] RssSyncService: Starting RSS Sync ',
        expected: 'RssSyncService: Starting RSS Sync',
      },
      {
        message: '[info][Jobs]: Starting scheduled job: Plex Watchlist Sync ',
        expected: '[Jobs]: Starting scheduled job: Plex Watchlist Sync',
      },
      {
        message: '[172.22.2.3:35704] [admin] Server configuration was transferred successfully.',
        expected: '[172.22.2.3:35704] [admin] Server configuration was transferred successfully.',
      },
    ];

    const { rerender } = render(
      <LogDetailModal log={{ ...sampleLog, id: 1, message: cases[0].message }} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />
    );

    for (const [idx, c] of cases.entries()) {
      rerender(
        <LogDetailModal log={{ ...sampleLog, id: idx + 1, message: c.message }} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />
      );
      expect(screen.getByRole('region', { name: 'Message text' }).textContent).toBe(c.expected);
    }
  });

  it('renders intact message payload for logs starting with an error sentence without a colon', () => {
    const haLog: LogEntry = {
      id: 935139,
      timestamp: '2026-11-06T13:48:59.825872+00:00',
      received_at: '2026-11-06T13:48:59.826000+00:00',
      source_ip: '192.168.1.50',
      source_alias: 'homeassistant',
      app_name: 'homeassistant',
      facility: 16,
      severity: 4,
      message: 'Error on Supervisor API: Timeout connecting to Supervisor',
      raw: '<132>1 2026-11-06T13:48:59.825872+00:00 - homeassistant - - [opentelemetry code.file.path="components/hassio/coordinator.py"] Error on Supervisor API: Timeout connecting to Supervisor',
    };

    render(
      <LogDetailModal
        log={haLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
      />
    );

    expect(screen.getByText('Error on Supervisor API: Timeout connecting to Supervisor')).toBeInTheDocument();
  });

  it('renders "Edit Docker Host" for active Docker endpoint log and calls onEditDockerHost', () => {
    const dockerLog: LogEntry = {
      id: 201,
      timestamp: '2026-10-12T10:00:00Z',
      received_at: '2026-10-12T10:00:00Z',
      source_ip: '192.168.1.50',
      source_alias: 'unraid-docker',
      app_name: 'plex',
      facility: 1,
      severity: 6,
      message: 'Container started',
      raw: 'Container started',
    };
    const mockEndpoints = [
      makeDockerEndpoint({
        id: 2,
        name: 'Unraid Docker',
        url: 'tcp://192.168.1.50:2375',
        source_alias: 'unraid-docker',
        enabled: true,
        tls_enabled: false,
        ca_cert: null,
        client_cert: null,
        has_client_key: false,
        exclude_containers: '',
        created_at: '2026-10-12T00:00:00Z',
        updated_at: '2026-10-12T00:00:00Z',
        is_connected: true,
        active_containers: 5,
      }),
    ];

    const handleEditDocker = vi.fn();
    render(
      <LogDetailModal
        log={dockerLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onEditDockerHost={handleEditDocker}
        dockerEndpoints={mockEndpoints}
      />
    );

    const editBtn = screen.getByRole('button', { name: /Edit Docker Host/i });
    expect(editBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Modify Host Alias/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Add Host Alias/i })).toBeNull();

    fireEvent.click(editBtn);
    expect(handleEditDocker).toHaveBeenCalledWith(2);
  });

  it('renders "Configure Docker Host" for a log from the deleted local Docker host and calls onManageDeletedDockerHost', () => {
    const deletedDockerLog: LogEntry = {
      id: 202,
      timestamp: '2026-10-12T10:00:00Z',
      received_at: '2026-10-12T10:00:00Z',
      source_ip: 'docker',
      source_alias: 'old-docker',
      app_name: 'plex',
      facility: 1,
      severity: 6,
      message: 'Container started',
      raw: 'Container started',
    };

    const handleManageDeleted = vi.fn();
    render(
      <LogDetailModal
        log={deletedDockerLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onManageDeletedDockerHost={handleManageDeleted}
        dockerEndpoints={[]}
      />
    );

    const configBtn = screen.getByRole('button', { name: /Configure Docker Host/i });
    expect(configBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Modify Host Alias/i })).toBeNull();
    expect(screen.getByText('Raw Container Output')).toBeInTheDocument();

    fireEvent.click(configBtn);
    expect(handleManageDeleted).toHaveBeenCalledWith({
      name: 'old-docker',
      ip: 'docker',
    });
  });

  it('treats a log from a deleted remote Docker host as a container log through the former aliases', () => {
    const formerLog: LogEntry = {
      id: 204,
      timestamp: '2026-11-03T10:00:00Z',
      received_at: '2026-11-03T10:00:00Z',
      source_ip: '192.168.1.60',
      source_alias: 'nas-docker',
      app_name: 'plex',
      facility: 1,
      severity: 6,
      message: 'Container started',
      raw: 'Container started',
    };

    const handleManageDeleted = vi.fn();
    const { rerender } = render(
      <LogDetailModal
        log={formerLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={vi.fn()}
        onManageDeletedDockerHost={handleManageDeleted}
        dockerEndpoints={[]}
        formerDockerAliases={['nas-docker']}
      />
    );

    expect(screen.getByText('Raw Container Output')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Configure Docker Host/i }));
    expect(handleManageDeleted).toHaveBeenCalledWith({ name: 'nas-docker', ip: '192.168.1.60' });

    // Without the list the same row reads as a host alias log
    rerender(
      <LogDetailModal
        log={formerLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={vi.fn()}
        onManageDeletedDockerHost={handleManageDeleted}
        dockerEndpoints={[]}
      />
    );
    expect(screen.queryByRole('button', { name: /Configure Docker Host/i })).toBeNull();
  });

  it('treats a facility 1 log sent over HTTP ingest as a host alias log, not a Docker log', () => {
    const httpLog: LogEntry = {
      id: 203,
      timestamp: '2026-10-21T02:00:00Z',
      received_at: '2026-10-21T02:00:00Z',
      source_ip: '192.168.10.12',
      source_alias: 'pve-node2',
      app_name: 'vzdump',
      facility: 1,
      severity: 6,
      message: 'INFO: Finished Backup of VM 100',
      raw: 'INFO: Finished Backup of VM 100',
    };

    const handleAddAlias = vi.fn();
    render(
      <LogDetailModal
        log={httpLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={handleAddAlias}
        onEditDockerHost={vi.fn()}
        onManageDeletedDockerHost={vi.fn()}
        dockerEndpoints={[]}
      />
    );

    expect(screen.queryByRole('button', { name: /Configure Docker Host/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Edit Docker Host/i })).toBeNull();
    expect(screen.getByText('Raw Log Record')).toBeInTheDocument();
    expect(screen.queryByText('Raw Container Output')).toBeNull();
    expect(screen.queryByText('Raw Syslog Packet')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Modify Host Alias/i }));
    expect(handleAddAlias).toHaveBeenCalledWith('192.168.10.12');
  });

  it('keeps an HTTP-ingested log from a Docker host machine out of that Docker host unless the alias matches', () => {
    const httpLog: LogEntry = {
      id: 204,
      timestamp: '2026-10-21T02:00:00Z',
      received_at: '2026-10-21T02:00:00Z',
      source_ip: '192.168.1.50',
      source_alias: 'unraid',
      app_name: 'backup-script',
      facility: 1,
      severity: 6,
      message: 'done',
      raw: 'done',
    };
    const mockEndpoints = [
      makeDockerEndpoint({
        id: 2,
        name: 'Unraid Docker',
        url: 'tcp://192.168.1.50:2375',
        source_alias: 'unraid-docker',
        enabled: true,
        tls_enabled: false,
        ca_cert: null,
        client_cert: null,
        has_client_key: false,
        exclude_containers: '',
        created_at: '2026-10-12T00:00:00Z',
        updated_at: '2026-10-12T00:00:00Z',
        is_connected: true,
        active_containers: 5,
      }),
    ];

    render(
      <LogDetailModal
        log={httpLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={vi.fn()}
        onEditDockerHost={vi.fn()}
        dockerEndpoints={mockEndpoints}
      />
    );

    expect(screen.queryByRole('button', { name: /Edit Docker Host/i })).toBeNull();
    expect(screen.getByRole('button', { name: /Modify Host Alias/i })).toBeInTheDocument();
    expect(screen.getByText('Raw Log Record')).toBeInTheDocument();
  });

  it('treats a facility 1 syslog packet from a configured Docker host machine as a syslog log', () => {
    const syslogLog: LogEntry = {
      ...sampleLog,
      id: 205,
      source_ip: '192.168.1.50',
      source_alias: 'unraid',
    };
    const mockEndpoints = [
      makeDockerEndpoint({
        id: 2,
        name: 'Unraid Docker',
        url: 'tcp://192.168.1.50:2375',
        source_alias: 'unraid',
        enabled: true,
        tls_enabled: false,
        ca_cert: null,
        client_cert: null,
        has_client_key: false,
        exclude_containers: '',
        created_at: '2026-10-12T00:00:00Z',
        updated_at: '2026-10-12T00:00:00Z',
        is_connected: true,
        active_containers: 5,
      }),
    ];

    render(
      <LogDetailModal
        log={syslogLog}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={vi.fn()}
        onEditDockerHost={vi.fn()}
        onManageDeletedDockerHost={vi.fn()}
        dockerEndpoints={mockEndpoints}
      />
    );

    expect(screen.queryByRole('button', { name: /Docker Host/i })).toBeNull();
    expect(screen.getByRole('button', { name: /Modify Host Alias/i })).toBeInTheDocument();
    expect(screen.getByText('Raw Syslog Packet')).toBeInTheDocument();
  });

  it('does not offer a Docker action for a log from an unknown host whose alias merely contains "docker"', () => {
    const log: LogEntry = {
      id: 206,
      timestamp: '2026-10-21T02:00:00Z',
      received_at: '2026-10-21T02:00:00Z',
      source_ip: '10.0.0.9',
      source_alias: 'docker-build-box',
      app_name: 'ci',
      facility: 1,
      severity: 6,
      message: 'build ok',
      raw: 'build ok',
    };

    render(
      <LogDetailModal
        log={log}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onAddAlias={vi.fn()}
        onManageDeletedDockerHost={vi.fn()}
        dockerEndpoints={[]}
      />
    );

    expect(screen.queryByRole('button', { name: /Configure Docker Host/i })).toBeNull();
    expect(screen.getByText('Raw Log Record')).toBeInTheDocument();
  });

  describe('opening a Surrounding Context row', () => {
    // contextLogs is oldest first, as the API returns it: 98, 99, the drawer's log (100), 101

    const StatefulDrawer: React.FC<{ onBufferNewer: () => void; onBufferOlder: () => void }> = ({ onBufferNewer, onBufferOlder }) => {
      const [shown, setShown] = React.useState<LogEntry>(sampleLog);
      return (
        <LogDetailModal
          log={shown}
          isOpen={true}
          onClose={vi.fn()}
          onExplainWithAi={vi.fn()}
          onNavigateNewer={onBufferNewer}
          onNavigateOlder={onBufferOlder}
          hasNewerLog={false}
          hasOlderLog={false}
          onInspectLog={setShown}
          logInList={false}
        />
      );
    };

    it('opens the clicked row, but not the drawer\'s own log', async () => {
      vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: 100, logs: contextLogs }));
      const onInspectLog = vi.fn();
      render(<LogDetailModal log={sampleLog} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} onInspectLog={onInspectLog} />);
      fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

      fireEvent.click(await screen.findByRole('button', { name: 'Open log #99' }));
      expect(onInspectLog).toHaveBeenCalledWith(contextLogs[1]);

      // A click elsewhere in a row opens it too, and its message is text, not a button (so it can be
      // selected); the drawer's own row has no button and opens nothing
      expect(screen.queryByRole('button', { name: contextLogs[0].message })).toBeNull();
      fireEvent.click(screen.getByText(contextLogs[0].message));
      expect(onInspectLog).toHaveBeenLastCalledWith(contextLogs[0]);
      expect(screen.queryByRole('button', { name: 'Open log #100' })).toBeNull();
      fireEvent.click(screen.getByText('#100'));
      expect(onInspectLog).toHaveBeenCalledTimes(2);
    });

    it('marks the drawer\'s own row with a left bar only, and keeps every row\'s text in line', async () => {
      vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: 100, logs: contextLogs }));
      const { container } = render(<LogDetailModal log={sampleLog} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
      await screen.findByText('#101');
      const rows = Array.from(container.ownerDocument.querySelectorAll<HTMLElement>('[data-log-id]'));
      expect(rows).toHaveLength(contextLogs.length);
      for (const row of rows) {
        // A colour on every side would also colour the divider under the row
        expect(row).not.toHaveClass('border-accent-500');
        expect(row).toHaveClass('border-l-2', row.dataset.logId === '100' ? 'border-l-accent-500' : 'border-l-transparent');
      }
    });

    it('steps Newer and Older through the context rows when the log is not in the caller\'s list', async () => {
      vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: 100, logs: contextLogs }));
      const onBufferNewer = vi.fn();
      const onBufferOlder = vi.fn();
      render(<StatefulDrawer onBufferNewer={onBufferNewer} onBufferOlder={onBufferOlder} />);
      fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
      await screen.findByText('#101');

      fireEvent.click(screen.getByRole('button', { name: 'Newer log' }));
      await screen.findByText(/Log Record #101/);
      await waitFor(() => expect(screen.getByRole('button', { name: 'Newer log' })).toBeDisabled());
      // A step keeps focus on the button pressed, so Enter can press it again
      const older = screen.getByRole('button', { name: 'Older log' });
      older.focus();
      fireEvent.click(older);
      await screen.findByText(/Log Record #100/);
      await waitFor(() => expect(screen.getByRole('button', { name: 'Older log' })).toBeEnabled());
      expect(document.activeElement).toBe(older);
      fireEvent.keyDown(document.body, { key: 'ArrowDown' });
      await screen.findByText(/Log Record #99/);
      await waitFor(() => expect(screen.getByRole('button', { name: 'Older log' })).toBeEnabled());
      fireEvent.keyDown(document.body, { key: 'j' });
      await screen.findByText(/Log Record #98/);
      await waitFor(() => expect(screen.getByRole('button', { name: 'Older log' })).toBeDisabled());
      expect(onBufferNewer).not.toHaveBeenCalled();
      expect(onBufferOlder).not.toHaveBeenCalled();
    });

    it('keeps the rows while the opened log\'s context loads, and moves focus to its row', async () => {
      const spy = vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValueOnce(makeLogContextResponse({ target_id: 100, logs: contextLogs }));
      let resolveSecond: (v: ReturnType<typeof makeLogContextResponse>) => void = () => {};
      spy.mockReturnValueOnce(new Promise((resolve) => { resolveSecond = resolve; }));
      render(<StatefulDrawer onBufferNewer={vi.fn()} onBufferOlder={vi.fn()} />);
      fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

      fireEvent.click(await screen.findByRole('button', { name: 'Open log #99' }));
      await screen.findByText(/Log Record #99/);
      expect(spy).toHaveBeenLastCalledWith(99, 10, false);
      expect(screen.queryByText(/Loading surrounding context/i)).toBeNull();
      expect(screen.getByText('#101')).toBeInTheDocument();
      const row = document.querySelector('[data-log-id="99"]');
      expect(document.activeElement).toBe(row);

      await act(async () => {
        resolveSecond(makeLogContextResponse({ target_id: 99, logs: contextLogs }));
      });
      expect(document.activeElement).toBe(document.querySelector('[data-log-id="99"]'));
      expect(screen.getByRole('button', { name: 'Open log #100' })).toBeInTheDocument();
    });
  });
});


describe('LogDetailModal context handling', () => {
  const mk = (id: number): LogEntry => ({
    id,
    timestamp: '2026-08-29T14:30:00.000Z',
    received_at: '2026-08-29T14:30:00.100Z',
    source_ip: '10.0.0.1',
    source_alias: 'host-a',
    app_name: 'app',
    facility: 1,
    severity: 3,
    message: `message ${id}`,
    raw: `raw ${id}`,
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('shows "Could not load context" when the context request fails', async () => {
    vi.spyOn(logsApi, 'fetchLogContext').mockRejectedValue(new Error('boom'));
    render(<LogDetailModal log={mk(1)} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
    fireEvent.click(screen.getByText(/Load Surrounding Context/i));
    expect(await screen.findByText('Could not load context')).toBeInTheDocument();
  });

  it('ignores a slow context response for a previous log', async () => {
    let resolveFirst: (v: any) => void = () => {};
    const spy = vi.spyOn(logsApi, 'fetchLogContext').mockImplementation((id: number) => {
      if (id === 1) {
        return new Promise((resolve) => {
          resolveFirst = resolve;
        });
      }
      return Promise.resolve(makeLogContextResponse({ target_id: 2, logs: [mk(2), { ...mk(77), message: 'context for two' }] }));
    });
    const { rerender } = render(
      <LogDetailModal log={mk(1)} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />
    );
    fireEvent.click(screen.getByText(/Load Surrounding Context/i));
    await waitFor(() => expect(spy).toHaveBeenCalledWith(1, 10, false));
    rerender(<LogDetailModal log={mk(2)} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
    expect(await screen.findByText('context for two')).toBeInTheDocument();
    resolveFirst({ target_id: 1, logs: [{ ...mk(55), message: 'stale context for one' }] });
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByText('stale context for one')).toBeNull();
    expect(screen.getByText('context for two')).toBeInTheDocument();
  });
});

describe('LogDetailModal AI setting, Newer / Older steps and context app names', () => {
  const log: LogEntry = {
    id: 500,
    timestamp: '2026-08-29T14:30:00.000Z',
    received_at: '2026-08-29T14:30:00.100Z',
    source_ip: '192.168.1.50',
    source_alias: 'proxmox-01',
    app_name: 'pveproxy',
    facility: 1,
    severity: 3,
    message: 'connection failed',
    raw: 'connection failed',
  };
  const ctx: LogEntry[] = [
    { ...log, id: 499, app_name: 'corosync-cluster-engine-daemon', message: 'token received' },
    log,
  ];

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  const renderNav = (overrides: Record<string, unknown> = {}) => {
    const onNewer = vi.fn();
    const onOlder = vi.fn();
    const utils = render(
      <LogDetailModal
        log={log}
        isOpen={true}
        onClose={vi.fn()}
        onExplainWithAi={vi.fn()}
        onNavigateNewer={onNewer}
        onNavigateOlder={onOlder}
        hasNewerLog={true}
        hasOlderLog={true}
        {...overrides}
      />
    );
    return { ...utils, onNewer, onOlder };
  };

  it('renders a muted "Explain with AI" entry with a hint when AI is off, and still calls the handler', () => {
    const onExplain = vi.fn();
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={onExplain} aiEnabled={false} />);
    const btn = screen.getByRole('button', { name: /Explain with AI/i });
    expect(tooltipOf(btn)).toBe('AI features are turned off in Settings');
    expect(btn.className).not.toContain('bg-accent-700');
    fireEvent.click(btn);
    expect(onExplain).toHaveBeenCalledWith(log);
  });

  it('renders the primary "Explain with AI" button without the hint when AI is on', () => {
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} aiEnabled={true} />);
    const btn = screen.getByRole('button', { name: /Explain with AI/i });
    expect(btn).not.toHaveAttribute('title');
    expect(btn.className).toContain('bg-accent-700');
  });

  it('hides "Inspect Target + Context" when AI is off', async () => {
    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: log.id, logs: ctx }));
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} aiEnabled={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
    await screen.findByText('token received');
    expect(screen.queryByRole('button', { name: /Inspect Target \+ Context/i })).toBeNull();
  });

  it('shows "Inspect Target + Context" when AI is on', async () => {
    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: log.id, logs: ctx }));
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} aiEnabled={true} />);
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
    expect(await screen.findByRole('button', { name: /Inspect Target \+ Context \(2 logs\)/i })).toBeInTheDocument();
  });

  it('labels the steps Newer and Older with their keyboard hints', () => {
    renderNav();
    expect(tooltipOf(screen.getByRole('button', { name: 'Newer log' }))).toBe('Newer log (Up or K)');
    expect(tooltipOf(screen.getByRole('button', { name: 'Older log' }))).toBe('Older log (Down or J)');
    expect(screen.queryByRole('button', { name: /Previous log/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Next log/i })).toBeNull();
  });

  it('maps ArrowUp and K to Newer, ArrowDown and J to Older', () => {
    const { onNewer, onOlder } = renderNav();
    fireEvent.keyDown(document.body, { key: 'ArrowUp' });
    fireEvent.keyDown(document.body, { key: 'k' });
    expect(onNewer).toHaveBeenCalledTimes(2);
    expect(onOlder).not.toHaveBeenCalled();
    fireEvent.keyDown(document.body, { key: 'ArrowDown' });
    fireEvent.keyDown(document.body, { key: 'j' });
    expect(onOlder).toHaveBeenCalledTimes(2);
    expect(onNewer).toHaveBeenCalledTimes(2);
  });

  it('does nothing at the ends of the list: buttons disabled and keys ignored', () => {
    const { onNewer, onOlder } = renderNav({ hasNewerLog: false, hasOlderLog: false });
    expect(screen.getByRole('button', { name: 'Newer log' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Older log' })).toBeDisabled();
    fireEvent.keyDown(document.body, { key: 'ArrowUp' });
    fireEvent.keyDown(document.body, { key: 'ArrowDown' });
    fireEvent.keyDown(document.body, { key: 'k' });
    fireEvent.keyDown(document.body, { key: 'j' });
    expect(onNewer).not.toHaveBeenCalled();
    expect(onOlder).not.toHaveBeenCalled();
  });

  it('ignores the keys while typing in a text field, select or editable element', () => {
    const { onNewer, onOlder } = renderNav();
    const input = document.createElement('input');
    const textarea = document.createElement('textarea');
    const select = document.createElement('select');
    const editable = document.createElement('div');
    editable.setAttribute('contenteditable', 'true');
    document.body.append(input, textarea, select, editable);
    try {
      for (const el of [input, textarea, select, editable]) {
        fireEvent.keyDown(el, { key: 'k' });
        fireEvent.keyDown(el, { key: 'j' });
        fireEvent.keyDown(el, { key: 'ArrowUp' });
        fireEvent.keyDown(el, { key: 'ArrowDown' });
      }
      expect(onNewer).not.toHaveBeenCalled();
      expect(onOlder).not.toHaveBeenCalled();
    } finally {
      input.remove();
      textarea.remove();
      select.remove();
      editable.remove();
    }
  });

  it('ignores the keys while another dialog is open on top of the drawer', () => {
    const { onNewer, onOlder } = renderNav();
    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    document.body.append(dialog);
    try {
      fireEvent.keyDown(document.body, { key: 'ArrowUp' });
      fireEvent.keyDown(document.body, { key: 'j' });
      expect(onNewer).not.toHaveBeenCalled();
      expect(onOlder).not.toHaveBeenCalled();
    } finally {
      dialog.remove();
    }
    fireEvent.keyDown(document.body, { key: 'ArrowUp' });
    expect(onNewer).toHaveBeenCalledTimes(1);
  });

  it('ignores the keys once the drawer is closed', () => {
    const { onNewer, rerender } = renderNav();
    rerender(
      <LogDetailModal log={log} isOpen={false} onClose={vi.fn()} onExplainWithAi={vi.fn()} onNavigateNewer={onNewer} hasNewerLog={true} />
    );
    fireEvent.keyDown(document.body, { key: 'ArrowUp' });
    expect(onNewer).not.toHaveBeenCalled();
  });

  it('shows each context row app name, truncated with the full name as a tooltip', async () => {
    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: log.id, logs: ctx }));
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
    await screen.findByText('token received');
    const apps = screen.getAllByTestId('context-app-name');
    expect(apps.map((a) => a.textContent)).toEqual(['pveproxy', 'corosync-cluster-engine-daemon']);
    expect(tooltipOf(apps[1])).toBe('corosync-cluster-engine-daemon');
    expect(apps[1].className).toContain('truncate');
  });

  it('lists surrounding context newest first, like the log stream', async () => {
    const older = { ...log, id: 498, message: 'older line' };
    const newer = { ...log, id: 501, message: 'newer line' };
    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: log.id, logs: [older, log, newer] }));
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
    await screen.findByText('newer line');
    const ids = screen.getAllByText(/^#\d+$/).map((el) => el.textContent);
    expect(ids).toEqual(['#501', '#500', '#498']);
  });

  it('hides the context app column when "Same App Only" is checked', async () => {
    vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: log.id, logs: [log] }));
    render(<LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));
    await waitFor(() => expect(screen.getAllByTestId('context-app-name').length).toBe(1));
    fireEvent.click(screen.getByRole('checkbox'));
    await waitFor(() => expect(logsApi.fetchLogContext).toHaveBeenLastCalledWith(log.id, 10, true));
    await screen.findAllByText('connection failed');
    expect(screen.queryByTestId('context-app-name')).toBeNull();
  });
});

describe('LogDetailModal "Create Alert Rule"', () => {
  const log: LogEntry = {
    id: 600,
    timestamp: '2026-08-29T14:30:00.000Z',
    received_at: '2026-08-29T14:30:00.100Z',
    source_ip: '192.168.1.50',
    source_alias: 'proxmox-01',
    app_name: 'pveproxy',
    facility: 1,
    severity: 3,
    message: 'connection failed',
    raw: 'connection failed',
  };

  const renderDrawer = (props: Partial<React.ComponentProps<typeof LogDetailModal>> = {}, shown: LogEntry = log) =>
    render(<LogDetailModal log={shown} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} {...props} />);
  const menuLabels = () => screen.getAllByRole('menuitem').map((item) => item.firstElementChild?.nextElementSibling?.firstElementChild?.textContent);

  it('offers drop, alert and severity rules from one button, each passing the log to its handler', () => {
    const onCreateDropRule = vi.fn();
    const onCreateAlertRule = vi.fn();
    const onSeverityRule = vi.fn();
    const match = vi.spyOn(severityRulesApi, 'matchSeverityRule');
    renderDrawer({ onCreateDropRule, onCreateAlertRule, onSeverityRule });
    expect(screen.queryByRole('button', { name: /Create Drop Rule/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /Create Alert Rule/i })).toBeNull();

    const button = screen.getByRole('button', { name: /Create Rule from Log/i });
    expect(button).toHaveAttribute('aria-haspopup', 'menu');
    expect(button).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(menuLabels()).toEqual(['Drop Rule', 'Alert Rule', 'Severity Rule']);
    // Each option has a one-line description in its name
    expect(screen.getByRole('menuitem', { name: /^Severity Rule.*another severity/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: /^Alert Rule/ }));
    expect(onCreateAlertRule).toHaveBeenCalledWith(log);
    expect(screen.queryByRole('menu')).toBeNull();

    chooseCreateRule('Drop Rule');
    expect(onCreateDropRule).toHaveBeenCalledWith(log);
    chooseCreateRule('Severity Rule');
    expect(onSeverityRule).toHaveBeenCalledWith(log, null);
    // A line kept at its sent severity needs no lookup
    expect(match).not.toHaveBeenCalled();
  });

  it('lists only the rule types the drawer was given, and shows no button with none', () => {
    const { unmount } = renderDrawer({ onCreateDropRule: vi.fn() });
    fireEvent.click(screen.getByRole('button', { name: /Create Rule from Log/i }));
    expect(menuLabels()).toEqual(['Drop Rule']);
    unmount();
    renderDrawer();
    expect(screen.queryByRole('button', { name: /Create Rule from Log/i })).toBeNull();
  });

  it('offers to modify the severity rule that changed the line', async () => {
    const rewritten: LogEntry = { ...log, severity: 6, sent_severity: 3 };
    const match = vi.spyOn(severityRulesApi, 'matchSeverityRule').mockResolvedValue({ rule_id: 7, rule_name: 'pveproxy as Info' });
    const onSeverityRule = vi.fn();
    renderDrawer({ onSeverityRule }, rewritten);
    expect(match).toHaveBeenCalledWith({
      source_alias: 'proxmox-01', source_ip: '192.168.1.50', app_name: 'pveproxy',
      message: 'connection failed', sent_severity: 3, severity: 6,
    });
    fireEvent.click(screen.getByRole('button', { name: /Create Rule from Log/i }));
    expect(await screen.findByRole('menuitem', { name: /^Modify Severity Rule.*"pveproxy as Info"/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: /^Modify Severity Rule/ }));
    expect(onSeverityRule).toHaveBeenCalledWith(rewritten, 7);
  });

  it('offers a new severity rule when no current rule changed the line', async () => {
    const rewritten: LogEntry = { ...log, severity: 6, sent_severity: 3 };
    const match = vi.spyOn(severityRulesApi, 'matchSeverityRule').mockResolvedValue({ rule_id: null, rule_name: null });
    const onSeverityRule = vi.fn();
    renderDrawer({ onSeverityRule }, rewritten);
    await act(async () => {});
    expect(match).toHaveBeenCalledTimes(1);
    chooseCreateRule('Severity Rule');
    expect(onSeverityRule).toHaveBeenCalledWith(rewritten, null);
  });

  it('moves through the menu with the arrow keys, and Escape closes it, not the drawer, returning focus', () => {
    const onClose = vi.fn();
    const onNavigateOlder = vi.fn();
    renderDrawer({ onClose, onNavigateOlder, hasOlderLog: true, onCreateDropRule: vi.fn(), onCreateAlertRule: vi.fn(), onSeverityRule: vi.fn() });
    const button = screen.getByRole('button', { name: /Create Rule from Log/i });
    fireEvent.click(button);
    const items = screen.getAllByRole('menuitem');
    expect(items[0]).toHaveFocus();
    fireEvent.keyDown(items[0], { key: 'ArrowDown' });
    expect(items[1]).toHaveFocus();
    fireEvent.keyDown(items[1], { key: 'ArrowUp' });
    fireEvent.keyDown(items[0], { key: 'ArrowUp' });
    expect(items[2]).toHaveFocus();
    // The arrow keys stay in the menu: the drawer does not step to another log
    expect(onNavigateOlder).not.toHaveBeenCalled();
    fireEvent.keyDown(items[2], { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(button).toHaveFocus();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('gives focus back to Create Rule before an option opens its dialog, so the dialog returns it there', () => {
    let focusedOnOpen: Element | null = null;
    const onCreateAlertRule = vi.fn(() => {
      focusedOnOpen = document.activeElement;
    });
    renderDrawer({ onCreateDropRule: vi.fn(), onCreateAlertRule, onSeverityRule: vi.fn() });
    chooseCreateRule('Alert Rule');
    expect(onCreateAlertRule).toHaveBeenCalled();
    expect(focusedOnOpen).toBe(screen.getByRole('button', { name: /Create Rule from Log/i }));
  });

  it('closes the menu on a click outside it', () => {
    renderDrawer({ onCreateDropRule: vi.fn() });
    fireEvent.click(screen.getByRole('button', { name: /Create Rule from Log/i }));
    fireEvent.pointerDown(screen.getByText('Facility'));
    expect(screen.queryByRole('menu')).toBeNull();
  });

  // jsdom applies no CSS, so these read the order the Tailwind classes give below and above the sm breakpoint
  const orderOf = (el: Element, phone: boolean): number => {
    if (!phone && el.classList.contains('sm:order-0')) return 0;
    const m = Array.from(el.classList).find((c) => /^order-\d+$/.test(c));
    return m ? Number(m.slice(6)) : 0;
  };
  const sectionNames = (phone: boolean): string[] => {
    const facility = screen.getByText('Facility');
    const body = facility.closest('.flex-col.gap-4')!;
    const name = (el: Element): string => {
      const text = el.textContent ?? '';
      if (text.includes('Create Rule from Log')) return 'actions';
      if (text.includes('Severity Code')) return 'info';
      if (text.includes('Message Payload')) return 'message';
      if (text.includes('Copy Raw')) return 'raw';
      if (text.includes('Surrounding Context')) return 'context';
      return 'other';
    };
    return Array.from(body.children)
      .map((el, i) => ({ el, i }))
      .sort((a, b) => orderOf(a.el, phone) - orderOf(b.el, phone) || a.i - b.i)
      .map(({ el }) => name(el));
  };

  it('on a phone shows the message right after the actions, with the timestamps and codes after the raw record', () => {
    render(
      <LogDetailModal log={log} isOpen={true} onClose={vi.fn()} onExplainWithAi={vi.fn()} aiEnabled={true}
        onAddAlias={vi.fn()} onCreateDropRule={vi.fn()} onCreateAlertRule={vi.fn()} onDeleteLog={vi.fn()} />
    );
    expect(sectionNames(true)).toEqual(['actions', 'message', 'raw', 'info', 'context']);
    expect(sectionNames(false)).toEqual(['actions', 'info', 'message', 'raw', 'context']);

    // Three actions in two columns (the third across both), then Explain with AI across both
    const ai = screen.getByRole('button', { name: /Explain with AI/i });
    expect(ai.parentElement).toHaveClass('grid', 'grid-cols-2', 'sm:flex');
    expect(ai).toHaveClass('col-span-2');
    expect(ai.parentElement).toHaveClass('[&>:nth-last-child(2):nth-child(odd)]:col-span-2');
    expect(Array.from(ai.parentElement!.children).map((b) => b.textContent)).toEqual([
      'Modify Host Alias', 'Create Rule from Log', 'Delete', 'Explain with AI',
    ]);
  });
});

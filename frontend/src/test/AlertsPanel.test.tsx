import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { AlertRule } from '../types.ts';
import { AlertsPanel, pathToAlertSubTab, alertSubTabToPath, parseIncidentIdFromUrl } from '../components/alerts/AlertsPanel.tsx';
import * as alertsApi from '../api/alerts.ts';
import * as notificationsApi from '../api/notifications.ts';
import * as dropRulesApi from '../api/dropRules.ts';
import * as logsApi from '../api/logs.ts';
import * as settingsApi from '../api/settings.ts';
import type { SettingsResponseData } from '../api/settings.ts';
import { stubDownloads } from './downloadStubs.ts';
import { ApiError } from '../api/client.ts';
import { chooseOption, optionLabels, shownValue } from './selectDropdownHelpers.ts';
import { makeAlertHistoryItem, makeAlertHistoryResponse, makeAlertPreset, makeAlertRule, makeAlertTestResponse, makeDropRule, makeLogFacetsResponse, makeMaintenanceSchedule, makeMaintenanceSessionDetail, makeMaintenanceWindowResponse } from './apiFixtures.ts';
import { getByTooltip, helpText, queryByTooltip } from './tooltipQueries.ts';

const mockRules: AlertRule[] = [
  makeAlertRule({
    id: 1,
    name: 'SSH Brute-Force Detection',
    rule_type: 'threshold',
    channel_id: 1,
    filter_app: 'sshd',
    filter_severity: null,
    match_pattern: 'Failed password',
    threshold_count: 5,
    window_seconds: 60,
    cooldown_seconds: 300,
    ai_enrichment: true,
    is_enabled: true,
    trigger_count: 2,
    last_triggered_at: '2026-09-18T10:00:00Z',
    suppress_until: null,
    created_at: '2026-09-18T09:00:00Z',
  }),
];

const mockPresets = [
  makeAlertPreset({
    id: 'ssh_bruteforce',
    name: 'SSH Brute-Force Detection',
    description: 'Detects repeated failed SSH authentication attempts from offending IP addresses.',
    rule_type: 'threshold',
    filter_app: 'sshd',
    filter_severity: null,
    match_pattern: 'Failed password',
    threshold_count: 5,
    window_seconds: 60,
    cooldown_seconds: 300,
    ai_enrichment: true,
    is_custom: false,
  }),
  makeAlertPreset({
    id: 'oom_killer',
    name: 'Kernel Out-Of-Memory (OOM) Kill',
    description: 'Detects Linux kernel out-of-memory killer invocations.',
    rule_type: 'pattern',
    filter_app: null,
    filter_severity: null,
    match_pattern: 'Out of memory: Kill process',
    threshold_count: 1,
    window_seconds: 60,
    cooldown_seconds: 300,
    ai_enrichment: true,
    is_custom: true,
  }),
];

const mockHistory = makeAlertHistoryResponse({
  items: [
    makeAlertHistoryItem({
      id: 10,
      rule_id: 1,
      rule_name: 'SSH Brute-Force Detection',
      channel_id: 1,
      trigger_count: 5,
      sample_log: 'Failed password for root from 192.168.1.100 port 22',
      incident_summary: 'Brute-force attack from host 192.168.1.100 against root.',
      ai_enrichment: true,
      triggered_at: '2026-09-18T10:00:00Z',
    }),
  ],
  total: 1,
  limit: 50,
  offset: 0,
});

const mockChannels = [
  {
    id: 1,
    name: 'Discord Ops',
    url: 'discord://webhook/********',
    is_enabled: true,
    created_at: '2026-09-18T08:00:00Z',
    updated_at: '2026-09-18T08:00:00Z',
  },
];

const mockDropRules = [
  makeDropRule({
    id: 1,
    source_pattern: '192.168.1.*',
    app_pattern: null,
    message_pattern: 'noise',
    is_regex: false,
    is_enabled: true,
    dropped_count: 15,
    created_at: '2026-09-18T10:00:00Z',
  }),
  makeDropRule({
    id: 2,
    source_pattern: null,
    app_pattern: null,
    message_pattern: 'debug test',
    is_regex: false,
    is_enabled: false,
    dropped_count: 0,
    created_at: '2026-09-18T10:05:00Z',
  }),
];

describe('AlertsPanel Component', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.history.pushState(null, '', '/operations/rules');
    vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(mockRules);
    vi.spyOn(alertsApi, 'fetchAlertPresets').mockResolvedValue(mockPresets);
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue(mockHistory);
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue(mockChannels);
    vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue(mockDropRules);
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
  });

  it('still shows the rules when the presets cannot be loaded', async () => {
    vi.spyOn(alertsApi, 'fetchAlertPresets').mockRejectedValue(new Error('presets failed'));
    render(<AlertsPanel />);
    expect(await screen.findByRole('button', { name: /Alert Rules.*1\s*\/\s*1/i })).toBeInTheDocument();
    expect(await screen.findByText('The alert presets could not be loaded.')).toBeInTheDocument();
  });

  it('renders Operations heading, subtitle-free layout, and enabled drop rules tab count', async () => {
    render(<AlertsPanel />);

    expect(screen.getByRole('heading', { level: 2, name: 'Operations / Alert Rules' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Operations / Alert Rules' }).querySelector('svg.lucide-activity')).toBeTruthy();
    // The page opens on its controls: no subtitle under the heading
    expect(screen.queryByText(/Configure real-time threshold/i)).toBeNull();

    // Verify top refresh button and Total active are removed
    expect(queryByTooltip(document.body, 'Refresh rules and status')).toBeNull();
    expect(screen.queryByText(/Total active:/i)).toBeNull();

    await waitFor(() => {
      // 1 enabled alert rule of 1 total in Option 1 split badge format
      expect(screen.getByRole('button', { name: /Alert Rules.*1\s*\/\s*1/i })).toBeInTheDocument();
      // 1 enabled drop rule out of 2 in Option 1 split badge format
      expect(screen.getByRole('button', { name: /Drop Rules.*1\s*\/\s*2/i })).toBeInTheDocument();
    });

    // On alert rules tab, New Rule and Alert Rules heading are visible
    expect(screen.getByRole('heading', { name: 'Alert Rules' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New Rule' })).toBeInTheDocument();

    // Switch to Drop Rules tab: Drop Rules heading and New Rule are visible
    const dropRulesTab = screen.getByRole('button', { name: /Drop Rules/i });
    fireEvent.click(dropRulesTab);

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Drop Rules' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'New Rule' })).toBeInTheDocument();
    });
  });

  it('names the rule type in each rules tab badge tooltip', async () => {
    render(<AlertsPanel />);
    await waitFor(() => {
      expect(getByTooltip(document.body, '1 of 1 alert rules active')).toBeInTheDocument();
    });
    expect(getByTooltip(document.body, '1 of 2 drop rules active')).toBeInTheDocument();
    expect(queryByTooltip(document.body, '1 of 1 rules active')).toBeNull();
  });

  it('maps pathname to corresponding AlertViewTab and vice versa', () => {
    expect(pathToAlertSubTab('/operations')).toBe('severity-rules');
    expect(pathToAlertSubTab('/operations/')).toBe('severity-rules');
    expect(pathToAlertSubTab('/operations/rules')).toBe('rules');
    expect(pathToAlertSubTab('/operations/history')).toBe('history');
    expect(pathToAlertSubTab('/operations/drop-rules')).toBe('drop-rules');
    expect(pathToAlertSubTab('/operations/drop')).toBe('drop-rules');
    expect(pathToAlertSubTab('/operations/severity-rules')).toBe('severity-rules');
    expect(pathToAlertSubTab('/operations/maintenance')).toBe('maintenance');

    // Permanent /rules/* aliases
    expect(pathToAlertSubTab('/rules')).toBe('severity-rules');
    expect(pathToAlertSubTab('/rules/rules')).toBe('rules');
    expect(pathToAlertSubTab('/rules/presets')).toBe('rules');
    expect(pathToAlertSubTab('/rules/quick-rules')).toBe('rules');
    expect(pathToAlertSubTab('/rules/history')).toBe('history');
    expect(pathToAlertSubTab('/rules/drop-rules')).toBe('drop-rules');
    expect(pathToAlertSubTab('/rules/drop')).toBe('drop-rules');
    expect(pathToAlertSubTab('/rules/severity-rules')).toBe('severity-rules');

    expect(alertSubTabToPath('rules')).toBe('/operations/rules');
    expect(alertSubTabToPath('history')).toBe('/operations/history');
    expect(alertSubTabToPath('drop-rules')).toBe('/operations/drop-rules');
    expect(alertSubTabToPath('severity-rules')).toBe('/operations/severity-rules');
  });

  it('renders alert rules and switches between tabs, and opens Presets modal', async () => {
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
      expect(screen.getByText('AI Enriched')).toBeInTheDocument();
      expect(screen.getByText('Fired 2x')).toBeInTheDocument();
    });

    // Open Alert Presets modal
    const presetsBtn = screen.getByRole('button', { name: /^Presets/i });
    fireEvent.click(presetsBtn);

    await waitFor(() => {
      expect(screen.getByText('Alert Presets Library')).toBeInTheDocument();
      expect(screen.getByText('Kernel Out-Of-Memory (OOM) Kill')).toBeInTheDocument();
      expect(screen.getByText(/^Ready-made rules for failing disks/)).toBeInTheDocument();
    });

    // Close Presets modal
    const closeDialogBtn = screen.getByRole('button', { name: 'Close dialog' });
    fireEvent.click(closeDialogBtn);

    await waitFor(() => {
      expect(screen.queryByText('Alert Presets Library')).not.toBeInTheDocument();
    });

    // Switch to History tab
    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 3, name: /^History/i })).toBeInTheDocument();
      expect(screen.getByText('AI Alert')).toBeInTheDocument();
    });

    // Expand row to view diagnosis summary
    const row = screen.getByText('SSH Brute-Force Detection');
    fireEvent.click(row);

    await waitFor(() => {
      expect(screen.getAllByText('Brute-force attack from host 192.168.1.100 against root.').length).toBeGreaterThan(0);
    });

    // Switch to Drop Rules tab
    const dropRulesTab = screen.getByRole('button', { name: /Drop Rules/i });
    fireEvent.click(dropRulesTab);

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Drop Rules' })).toBeInTheDocument();
    });
  });

  it('allows toggling an alert rule status and dynamically updates the tab counter', async () => {
    const updateSpy = vi.spyOn(alertsApi, 'updateAlertRule').mockResolvedValue({
      ...mockRules[0],
      is_enabled: false,
    });

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Alert Rules.*1\s*\/\s*1/i })).toBeInTheDocument();
    });

    const toggleBtn = getByTooltip(document.body, 'Click to disable');
    fireEvent.click(toggleBtn);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(1, { is_enabled: false });
      expect(screen.getByRole('button', { name: /Alert Rules.*0\s*\/\s*1/i })).toBeInTheDocument();
    });
  });

  it('opens create modal and submits a new alert rule', async () => {
    const createSpy = vi.spyOn(alertsApi, 'createAlertRule').mockResolvedValue(makeAlertRule({
      id: 2,
      name: 'Nginx 502 Bad Gateway',
      rule_type: 'threshold',
      channel_id: 1,
      filter_app: 'nginx',
      filter_severity: 3,
      match_pattern: '502 Bad Gateway',
      threshold_count: 10,
      window_seconds: 60,
      cooldown_seconds: 300,
      ai_enrichment: true,
      is_enabled: true,
      trigger_count: 0,
      created_at: '2026-09-18T11:00:00Z',
    }));

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    const newBtn = screen.getByRole('button', { name: 'New Rule' });
    fireEvent.click(newBtn);

    expect(screen.getByRole('heading', { name: 'Create New Alert Rule' })).toBeInTheDocument();

    const nameInput = screen.getByPlaceholderText('e.g. Critical Auth Failure Spike');
    fireEvent.change(nameInput, { target: { value: 'Nginx 502 Bad Gateway' } });

    const saveBtn = screen.getByRole('button', { name: 'Create Rule' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalled();
      expect(screen.getByText('Nginx 502 Bad Gateway')).toBeInTheDocument();
    });
  });

  it('installs a 1-click quick rule preset', async () => {
    const installSpy = vi.spyOn(alertsApi, 'installAlertPreset').mockResolvedValue(makeAlertRule({
      id: 3,
      name: 'Kernel Out-Of-Memory (OOM) Kill',
      rule_type: 'pattern',
      channel_id: null,
      filter_app: null,
      filter_severity: null,
      match_pattern: 'Out of memory: Kill process',
      threshold_count: 1,
      window_seconds: 60,
      cooldown_seconds: 300,
      ai_enrichment: true,
      is_enabled: true,
      trigger_count: 0,
      created_at: '2026-09-18T12:00:00Z',
    }));

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    // Open Presets modal
    const presetsBtn = screen.getByRole('button', { name: /^Presets/i });
    fireEvent.click(presetsBtn);

    await waitFor(() => {
      expect(screen.getByText('Kernel Out-Of-Memory (OOM) Kill')).toBeInTheDocument();
      expect(screen.getByText('Custom')).toBeInTheDocument();
    });

    const installBtns = screen.getAllByRole('button', { name: /Install Rule/i });
    fireEvent.click(installBtns[0]);

    await waitFor(() => {
      expect(installSpy).toHaveBeenCalled();
    });
  });

  it('renders failed status badge for failed AI analysis and shows Test Rule button', async () => {
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue({
      items: [
        makeAlertHistoryItem({
          id: 11,
          rule_id: 1,
          rule_name: 'SSH Brute-Force Detection',
          channel_id: 1,
          trigger_count: 5,
          sample_log: 'Failed password for root',
          incident_summary: 'AI analysis failed: Gemini API error 504 DEADLINE_EXCEEDED',
          ai_enrichment: true,
          triggered_at: '2026-09-18T10:05:00Z',
        }),
      ],
      total: 1,
      limit: 50,
      offset: 0,
    });

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    // Verify Test Rule button
    const testBtn = getByTooltip(document.body, 'Test Rule');
    expect(testBtn).toBeInTheDocument();

    // Switch to History tab
    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);

    await waitFor(() => {
      expect(screen.getByText('AI Alert')).toBeInTheDocument();
      expect(screen.getByText(/AI analysis failed/i)).toBeInTheDocument();
    });

    const viewBtn = screen.getByRole('button', { name: 'View' });
    fireEvent.click(viewBtn);

    await waitFor(() => {
      expect(screen.getByText('Failed')).toBeInTheDocument();
      expect(screen.getByText('Failure Details')).toBeInTheDocument();
    });
  });

  it('renders Complete badge when AI diagnosis describes a system failure without AI engine error', async () => {
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue({
      items: [
        makeAlertHistoryItem({
          id: 12,
          rule_id: 1,
          rule_name: 'Kernel Hardware Watchdog',
          channel_id: 1,
          trigger_count: 1,
          sample_log: 'Critical hardware watchdog fired',
          incident_summary: 'The system experienced a critical emergency failure triggered by a hardware watchdog timer expiration. Root Cause: Kernel deadlock. Remediation: Check hardware health.',
          ai_enrichment: true,
          ai_model: 'gemini-2.5-flash',
          triggered_at: '2026-09-18T10:10:00Z',
        }),
      ],
      total: 1,
      limit: 50,
      offset: 0,
    });

    render(<AlertsPanel />);

    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);

    await waitFor(() => {
      expect(screen.getByText('Kernel Hardware Watchdog')).toBeInTheDocument();
      expect(screen.getByText('AI Alert')).toBeInTheDocument();
      expect(screen.queryByText('Failed')).not.toBeInTheDocument();
    });

    // Click View button to expand details
    const viewBtn = screen.getByRole('button', { name: 'View' });
    fireEvent.click(viewBtn);

    await waitFor(() => {
      expect(screen.getByText('Model:')).toBeInTheDocument();
      expect(screen.getByText('gemini-2.5-flash')).toBeInTheDocument();
      expect(screen.getByText('AI Incident Diagnosis & Remediation')).toBeInTheDocument();
      expect(screen.getByText('Triggering Log Snippet')).toBeInTheDocument();
      expect(getByTooltip(document.body, 'Copy triggering log')).toBeInTheDocument();
    });
  });

  it('prompts confirmation modal when deleting a single incident history item', async () => {
    const deleteSpy = vi.spyOn(alertsApi, 'deleteAlertHistoryItem').mockResolvedValue({ status: 'ok' });

    render(<AlertsPanel />);

    // Switch to History tab
    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    const deleteBtn = getByTooltip(document.body, 'Delete history record');
    fireEvent.click(deleteBtn);

    // Confirmation modal should appear
    expect(screen.getByRole('heading', { name: 'Delete Incident Record' })).toBeInTheDocument();
    expect(screen.getByText(/Are you sure you want to delete this incident record/i)).toBeInTheDocument();

    // Confirm deletion
    const confirmBtn = screen.getByRole('button', { name: 'Delete Record' });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(10);
      expect(screen.queryByRole('heading', { name: 'Delete Incident Record' })).toBeNull();
    });
  });

  it('opens test modal with Play icon and allows running test', async () => {
    const testSpy = vi.spyOn(alertsApi, 'testAlertRule').mockResolvedValue(makeAlertTestResponse({
      matched: true,
      extracted_ip: '192.168.1.100',
    }));

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    const testBtn = getByTooltip(document.body, 'Test Rule');
    expect(testBtn.querySelector('svg.lucide-play')).toBeTruthy();
    fireEvent.click(testBtn);

    expect(screen.getByRole('heading', { name: /Dry-Run Test:/i })).toBeInTheDocument();

    const runBtn = screen.getByRole('button', { name: 'Run Test' });
    fireEvent.click(runBtn);

    await waitFor(() => {
      expect(testSpy).toHaveBeenCalled();
      expect(screen.getByText('Pattern Matched Successfully')).toBeInTheDocument();
      expect(screen.getByText('192.168.1.100')).toBeInTheDocument();
    });
  });

  it('displays History table headers and opens modal overlay on incident row click', async () => {
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);

    await waitFor(() => {
      expect(screen.getByText('Target / Rule')).toBeInTheDocument();
      expect(screen.getByText('Summary')).toBeInTheDocument();
      expect(screen.queryByText('Sample Log')).toBeNull();
    });

    // Click on the incident row (matching rule name in Target / Rule column)
    const row = await screen.findByText('SSH Brute-Force Detection');
    fireEvent.click(row);

    // Verify modal overlay opens with Incident Alert Details title
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Incident Alert Details' })).toBeInTheDocument();
      expect(screen.getByText('Failed password for root from 192.168.1.100 port 22')).toBeInTheDocument();
      expect(screen.getByText('Triggering Log Snippet')).toBeInTheDocument();
    });

    // Close modal
    const closeBtn = screen.getByRole('button', { name: 'Close dialog' });
    fireEvent.click(closeBtn);

    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Incident Alert Details' })).toBeNull();
    });
  });

  it('reads the incident id from /operations/history?id=N and legacy /rules/history?id=N', () => {
    window.history.pushState(null, '', '/operations/history?id=42');
    expect(parseIncidentIdFromUrl()).toBe(42);
    window.history.pushState(null, '', '/rules/history?id=42');
    expect(parseIncidentIdFromUrl()).toBe(42);
    window.history.pushState(null, '', '/operations/rules?id=42');
    expect(parseIncidentIdFromUrl()).toBeNull();
    window.history.pushState(null, '', '/rules/rules?id=42');
    expect(parseIncidentIdFromUrl()).toBeNull();
    for (const bad of ['', '0', '-3', '4x', '1.5']) {
      window.history.pushState(null, '', `/operations/history?id=${bad}`);
      expect(parseIncidentIdFromUrl()).toBeNull();
    }
  });

  it('opens the incident a notification link names, even when it is not on the first page', async () => {
    const linked = makeAlertHistoryItem({
      ...mockHistory.items[0],
      id: 77,
      rule_name: 'Disk Full',
      sample_log: 'No space left on device',
    });
    const fetchItem = vi.spyOn(alertsApi, 'fetchAlertHistoryItem').mockResolvedValue(linked);
    window.history.pushState(null, '', '/operations/history?id=77');
    render(<AlertsPanel />);

    expect(await screen.findByRole('heading', { name: 'Incident Alert Details' })).toBeInTheDocument();
    expect(screen.getByText('No space left on device')).toBeInTheDocument();
    expect(fetchItem).toHaveBeenCalledWith(77);

    // Closing it leaves the plain history URL, so a reload does not open it again
    fireEvent.click(screen.getByRole('button', { name: 'Close dialog' }));
    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'Incident Alert Details' })).toBeNull();
    });
    expect(window.location.pathname + window.location.search).toBe('/operations/history');
  });

  it('opens the incident from a legacy /rules/history?id=N notification link', async () => {
    const linked = makeAlertHistoryItem({
      ...mockHistory.items[0],
      id: 78,
      rule_name: 'Legacy Link Test',
      sample_log: 'Legacy path log line',
    });
    const fetchItem = vi.spyOn(alertsApi, 'fetchAlertHistoryItem').mockResolvedValue(linked);
    window.history.pushState(null, '', '/rules/history?id=78');
    render(<AlertsPanel />);

    expect(await screen.findByRole('heading', { name: 'Incident Alert Details' })).toBeInTheDocument();
    expect(screen.getByText('Legacy path log line')).toBeInTheDocument();
    expect(fetchItem).toHaveBeenCalledWith(78);
  });

  it('says so when the linked incident no longer exists', async () => {
    vi.spyOn(alertsApi, 'fetchAlertHistoryItem').mockRejectedValue(
      new ApiError(404, 'Alert history record 77 not found.')
    );
    window.history.pushState(null, '', '/rules/history?id=77');
    render(<AlertsPanel />);

    expect(
      await screen.findByText('Incident record 77 was not found. It may have been deleted or removed by retention.')
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Incident Alert Details' })).toBeNull();
    expect(window.location.search).toBe('');
  });

  it('does not fetch a single incident without an id in the URL', async () => {
    const fetchItem = vi.spyOn(alertsApi, 'fetchAlertHistoryItem');
    window.history.pushState(null, '', '/rules/history');
    render(<AlertsPanel />);
    await screen.findByText('Target / Rule');
    expect(fetchItem).not.toHaveBeenCalled();
  });

  it('synchronizes alert subtab URLs and updates on browser popstate', async () => {
    const pushStateSpy = vi.spyOn(window.history, 'pushState');
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
    });

    // Click Drop Rules
    const dropRulesTab = screen.getByRole('button', { name: /Drop Rules/i });
    fireEvent.click(dropRulesTab);
    // Let the tab's data load land inside act
    await act(async () => {});
    expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/operations/drop-rules');

    // Click History
    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);
    await act(async () => {});
    expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/operations/history');

    // Click Alert Rules
    const rulesTab = screen.getByRole('button', { name: /Alert Rules/i });
    fireEvent.click(rulesTab);
    await act(async () => {});
    expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/operations/rules');
  });

  it('installs alert preset from presets modal with target channel', async () => {
    const installSpy = vi.spyOn(alertsApi, 'installAlertPreset').mockResolvedValue(makeAlertRule({
      id: 3,
      name: 'Kernel Out-Of-Memory (OOM) Kill',
      rule_type: 'pattern',
      channel_id: 1,
      filter_app: null,
      filter_severity: null,
      match_pattern: 'Out of memory: Kill process',
      threshold_count: 1,
      window_seconds: 60,
      cooldown_seconds: 300,
      ai_enrichment: true,
      is_enabled: true,
      trigger_count: 0,
      last_triggered_at: null,
      suppress_until: null,
      created_at: '2026-09-18T12:00:00Z',
    }));

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Presets/i })).toBeInTheDocument();
    });

    // Open Presets modal
    fireEvent.click(screen.getByRole('button', { name: /^Presets/i }));

    await waitFor(() => {
      expect(screen.getByText('Alert Presets Library')).toBeInTheDocument();
    });

    // Select target channel
    const channelSelect = screen.getByLabelText(/Notification Target:/i);
    chooseOption(channelSelect, mockChannels[0].name);
    expect(shownValue(channelSelect)).toBe(mockChannels[0].name);

    // Install OOM killer preset (second preset)
    const installBtns = screen.getAllByRole('button', { name: /Install Rule/i });
    fireEvent.click(installBtns[0]); // OOM is not already installed

    await waitFor(() => {
      expect(installSpy).toHaveBeenCalledWith('oom_killer', 1, true);
      expect(screen.getByText(/Alert preset "Kernel Out-Of-Memory \(OOM\) Kill" installed and active\./i)).toBeInTheDocument();
    });
  });

  it('installs a preset as History only from the presets modal', async () => {
    const installSpy = vi.spyOn(alertsApi, 'installAlertPreset').mockResolvedValue(makeAlertRule({
      id: 3, name: 'Kernel Out-Of-Memory (OOM) Kill', rule_type: 'pattern', notify: false,
    }));
    render(<AlertsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /^Presets/i }));
    await screen.findByText('Alert Presets Library');
    const channelSelect = screen.getByLabelText(/Notification Target:/i);
    expect(optionLabels(channelSelect).at(-1)).toBe('None (History only)');
    chooseOption(channelSelect, 'None (History only)');
    fireEvent.click(screen.getAllByRole('button', { name: /Install Rule/i })[0]);
    await waitFor(() => {
      expect(installSpy).toHaveBeenCalledWith('oom_killer', null, false);
    });
  });

  it('offers None (History only) in the presets modal with no notification target, and installs without notifying', async () => {
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue([]);
    const installSpy = vi.spyOn(alertsApi, 'installAlertPreset').mockResolvedValue(makeAlertRule({
      id: 3, name: 'Kernel Out-Of-Memory (OOM) Kill', rule_type: 'pattern', notify: false,
    }));
    render(<AlertsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /^Presets/i }));
    await screen.findByText('Alert Presets Library');
    const channelSelect = screen.getByLabelText(/Notification Target:/i);
    expect(optionLabels(channelSelect)).toEqual(['All Enabled Targets', 'None (History only)']);
    // All Enabled Targets with no target: the hint says how to add one
    expect(screen.getByTestId('alert-presets-no-channels-warning')).toHaveTextContent(/No notification targets yet: add one in Settings > Application/);
    chooseOption(channelSelect, 'None (History only)');
    expect(screen.queryByTestId('alert-presets-no-channels-warning')).toBeNull();
    fireEvent.click(screen.getAllByRole('button', { name: /Install Rule/i })[0]);
    await waitFor(() => {
      expect(installSpy).toHaveBeenCalledWith('oom_killer', null, false);
    });
  });

  it('displays updated description without QueueConsumer and matches Rule Guide link styling in modal', async () => {
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(helpText('Alert Rules')).toBe('Each rule is checked against new logs as they arrive, after the severity and drop rules have run.');
      expect(screen.queryByText(/by QueueConsumer/)).toBeNull();
    });

    // Open Create Rule modal
    const newRuleBtn = screen.getByRole('button', { name: 'New Rule' });
    fireEvent.click(newRuleBtn);

    await waitFor(() => {
      const docLink = getByTooltip(document.body, 'Open Alert Rules Documentation');
      expect(docLink).toBeInTheDocument();
      expect(docLink.className).toContain('hover:underline');
      expect(docLink.className).toContain('inline-flex');
    });
  });

  it('highlights inactive or missing notification channel on rules without extra pill', async () => {
    const rulesWithBadChannel: AlertRule[] = [
      makeAlertRule({
        id: 99,
        name: 'Orphan Channel Rule',
        rule_type: 'threshold',
        channel_id: 999, // channel 999 does not exist
        filter_app: 'nginx',
        filter_severity: null,
        match_pattern: 'error',
        threshold_count: 1,
        window_seconds: 60,
        cooldown_seconds: 300,
        ai_enrichment: false,
        is_enabled: true,
        trigger_count: 0,
        last_triggered_at: null,
        suppress_until: null,
        created_at: '2026-09-18T09:00:00Z',
      }),
      makeAlertRule({
        id: 100,
        name: 'All Channels Rule',
        rule_type: 'threshold',
        channel_id: null,
        filter_app: null,
        filter_severity: null,
        match_pattern: null,
        threshold_count: 1,
        window_seconds: 60,
        cooldown_seconds: 300,
        ai_enrichment: false,
        is_enabled: true,
        trigger_count: 0,
        last_triggered_at: null,
        suppress_until: null,
        created_at: '2026-09-18T09:00:00Z',
      }),
    ];

    const channelsWithDisabled = [
      {
        id: 1,
        name: 'Discord Ops',
        url: 'discord://webhook/********',
        is_enabled: false,
        created_at: '2026-09-18T08:00:00Z',
        updated_at: '2026-09-18T08:00:00Z',
      },
    ];

    vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(rulesWithBadChannel);
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue(channelsWithDisabled);
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('Orphan Channel Rule')).toBeInTheDocument();
      expect(screen.queryByText('Channel Inactive')).toBeNull();
      expect(screen.getByText('(Target not found or deleted)')).toBeInTheDocument();
      expect(screen.getByText('All Channels Rule')).toBeInTheDocument();
      expect(screen.getByText('(1 or more targets disabled)')).toBeInTheDocument();
    });
  });

  it('exports all alert rules when Export all rules is clicked in the overflow menu', async () => {
    const exportSpy = vi.spyOn(alertsApi, 'exportAllAlertRules').mockResolvedValue(
      new Blob([JSON.stringify({ version: '1', alert_rules: [] })], { type: 'application/json' })
    );

    const restoreDownloads = stubDownloads();
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'More actions' })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Export all rules' }));
    expect(exportSpy).toHaveBeenCalled();
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:export'));
    expect(URL.createObjectURL).toHaveBeenCalledWith(await exportSpy.mock.results[0].value);
    restoreDownloads();
  });

  it('exports a single alert rule when row Export button is clicked', async () => {
    const exportSpy = vi.spyOn(alertsApi, 'exportSingleAlertRule').mockResolvedValue(
      new Blob([JSON.stringify({ version: '1', alert_rule: {} })], { type: 'application/json' })
    );

    const restoreDownloads = stubDownloads();
    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByLabelText('Export rule SSH Brute-Force Detection')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByLabelText('Export rule SSH Brute-Force Detection'));
    expect(exportSpy).toHaveBeenCalledWith(1);
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:export'));
    restoreDownloads();
  });

  it('imports alert rules from a JSON file and displays feedback', async () => {
    const importSpy = vi.spyOn(alertsApi, 'importAlertRules').mockResolvedValue({
      imported: 2,
      skipped: 0,
      errors: [],
    });

    const { container } = render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'More actions' })).toBeInTheDocument();
    });

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeInTheDocument();

    const file = new File([JSON.stringify({ alert_rules: [] })], 'rules.json', { type: 'application/json' });
    fireEvent.change(fileInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(importSpy).toHaveBeenCalled();
      expect(screen.getByText(/Imported 2 rules \(0 skipped\)\./i)).toBeInTheDocument();
    });
  });

  it('reports import errors from the server and a file that is not JSON', async () => {
    const importSpy = vi
      .spyOn(alertsApi, 'importAlertRules')
      .mockResolvedValue({ imported: 1, skipped: 0, errors: ["Rule 'X': invalid filter_severity value."] });
    const { container } = render(<AlertsPanel />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'More actions' })).toBeInTheDocument());
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;

    fireEvent.change(fileInput, { target: { files: [new File(['{}'], 'rules.json')] } });
    await waitFor(() =>
      expect(
        screen.getByText("Imported 1, skipped 0. Errors: Rule 'X': invalid filter_severity value.")
      ).toBeInTheDocument()
    );

    fireEvent.change(fileInput, { target: { files: [new File(['not json'], 'rules.json')] } });
    await waitFor(() => expect(screen.getByText(/not valid JSON/)).toBeInTheDocument());
    expect(importSpy).toHaveBeenCalledTimes(1);
  });

  it('refreshes the incident list every 10 seconds on History and leaves the maintenance poll to the Navbar', async () => {
    window.history.pushState(null, '', '/rules/history');
    const historySpy = vi.mocked(alertsApi.fetchAlertHistory);
    const maintenanceSpy = vi.mocked(alertsApi.fetchMaintenanceWindow);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<AlertsPanel />);
      await screen.findAllByText('SSH Brute-Force Detection');
      const historyCalls = historySpy.mock.calls.length;
      const maintenanceCalls = maintenanceSpy.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10000);
      });
      expect(historySpy.mock.calls.length).toBe(historyCalls + 1);
      expect(maintenanceSpy.mock.calls.length).toBe(maintenanceCalls);

      // The Navbar's poll result reaches the panel through its event
      act(() => {
        window.dispatchEvent(
          new CustomEvent('maintenance-updated', {
            detail: { active: true, until: '2099-01-01T00:00:00Z', schedules: [] },
          })
        );
      });
      expect(screen.getByText('Active')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not refetch maintenance at once for a window that ends more than 24.8 days ahead', async () => {
    // setTimeout runs a delay above 2^31-1 ms (about 24.8 days) after 1 ms
    const until = new Date(Date.now() + 30 * 24 * 3600 * 1000).toISOString();
    const maintenanceSpy = vi
      .mocked(alertsApi.fetchMaintenanceWindow)
      .mockResolvedValue(makeMaintenanceWindowResponse({ active: true, until, schedules: [] }));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<AlertsPanel />);
      await screen.findAllByText('Active');
      const calls = maintenanceSpy.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      expect(maintenanceSpy.mock.calls.length).toBe(calls);
    } finally {
      vi.useRealTimers();
    }
  });

  it('refetches maintenance just after a window ends', async () => {
    const until = new Date(Date.now() + 60 * 1000).toISOString();
    const maintenanceSpy = vi
      .mocked(alertsApi.fetchMaintenanceWindow)
      .mockResolvedValue(makeMaintenanceWindowResponse({ active: true, until, schedules: [] }));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<AlertsPanel />);
      await screen.findAllByText('Active');
      const calls = maintenanceSpy.mock.calls.length;
      maintenanceSpy.mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null, schedules: [] }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61000);
      });
      expect(maintenanceSpy.mock.calls.length).toBe(calls + 1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('auto-dismisses success feedback after 5 seconds', async () => {
    vi.spyOn(alertsApi, 'importAlertRules').mockResolvedValue({ imported: 1, skipped: 0, errors: [] });

    const { container } = render(<AlertsPanel />);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'More actions' })).toBeInTheDocument();
    });

    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
      const file = new File([JSON.stringify({ alert_rules: [] })], 'rules.json', { type: 'application/json' });
      fireEvent.change(fileInput, { target: { files: [file] } });

      await waitFor(() => {
        expect(screen.getByText(/Imported 1 rules? \(0 skipped\)\./i)).toBeInTheDocument();
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(5100);
      });
      expect(screen.queryByText(/Imported 1 rules? \(0 skipped\)\./i)).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders combined History table with on-demand and alert badges and opens details', async () => {
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue({
      items: [
        makeAlertHistoryItem({
          id: 1,
          rule_id: null,
          rule_name: 'On-Demand Analysis',
          channel_id: null,
          trigger_count: 3,
          sample_log: null,
          incident_summary: '## Summary\nContainer memory leak detected.\n\n## Root Cause\nOOM.\n\n## Actionable Remediation\nRestart container.',
          ai_enrichment: true,
          ai_model: 'gemini-3.7-flash',
          ai_audit_id: 101,
          triggered_at: '2026-09-25T14:30:00Z',
          source_alias: 'docker',
          app_name: 'web-api',
          tokens_used: 1250,
          tokens_in: 900,
          tokens_out: 350,
        }),
        makeAlertHistoryItem({
          id: 2,
          rule_id: 1,
          rule_name: 'SSH Brute-Force Detection',
          channel_id: 1,
          trigger_count: 10,
          sample_log: 'Failed password for root',
          incident_summary: 'Brute-force password guessing attack.',
          ai_enrichment: true,
          ai_model: 'gemini-3.7-flash',
          ai_audit_id: 102,
          triggered_at: '2026-09-25T14:00:00Z',
          tokens_used: 800,
        }),
        makeAlertHistoryItem({
          id: 3,
          rule_id: 2,
          rule_name: 'Nginx Error Spike',
          channel_id: null,
          trigger_count: 50,
          sample_log: '502 Bad Gateway',
          incident_summary: null,
          ai_enrichment: false,
          triggered_at: '2026-09-25T13:00:00Z',
        }),
      ],
      total: 3,
      limit: 50,
      offset: 0,
    });

    render(<AlertsPanel />);

    // Switch to History tab
    const historyTab = screen.getByRole('button', { name: /^History/i });
    fireEvent.click(historyTab);

    await waitFor(() => {
      expect(screen.getByText('On-Demand')).toBeInTheDocument();
      expect(screen.getByText('AI Alert')).toBeInTheDocument();
      expect(screen.getByText('Alert')).toBeInTheDocument();
      expect(screen.getByText('docker • web-api')).toBeInTheDocument();
      expect(screen.getByText('SSH Brute-Force Detection')).toBeInTheDocument();
      expect(screen.getByText('Nginx Error Spike')).toBeInTheDocument();
      // Clean summary should strip ## Summary
      expect(screen.getByText('Container memory leak detected.')).toBeInTheDocument();
    });

    // Ensure no cross-link banner to Storage is displayed
    expect(screen.queryByText(/Looking for AI token usage audits and raw prompt histories/i)).not.toBeInTheDocument();

    // Click on On-Demand row to open Historical AI Analysis modal
    const onDemandRow = screen.getByText('docker • web-api');
    fireEvent.click(onDemandRow);

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Historical AI Analysis' })).toBeInTheDocument();
      expect(screen.getByText(/1,250/)).toBeInTheDocument();
      expect(screen.getByText(/900 in/)).toBeInTheDocument();
      expect(screen.getByText(/350 out/)).toBeInTheDocument();
    });

    // Close modal
    fireEvent.click(screen.getByLabelText('Close dialog'));

    // Click on SSH Brute-Force row which has sample_log
    const sshRow = screen.getByText('SSH Brute-Force Detection');
    fireEvent.click(sshRow);
    await waitFor(() => {
      expect(screen.getByText('Triggering Log Snippet')).toBeInTheDocument();
      expect(screen.getByText('Failed password for root')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByLabelText('Close dialog'));
  });

  it('correctly maps maintenance sub-tab paths', () => {
    expect(pathToAlertSubTab('/operations/maintenance')).toBe('maintenance');
    expect(pathToAlertSubTab('/rules/maintenance')).toBe('maintenance');
    expect(alertSubTabToPath('maintenance')).toBe('/operations/maintenance');
  });

  it('renders active maintenance banner on the main rules tab and switches to maintenance sub-tab via Manage Maintenance button', async () => {
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T15:00:00Z',
      schedule_name: null,
      on_demand_until: '2026-09-26T15:00:00Z',
      schedules: [],
    }));

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('Maintenance Window Active')).toBeInTheDocument();
      expect(screen.getByText('On-Demand')).toBeInTheDocument();
      expect(screen.getByText(/Alert notifications are silenced/i)).toBeInTheDocument();
    });

    // Manage button switches to maintenance sub-tab
    const manageBtn = screen.getByRole('button', { name: 'Manage Maintenance' });
    fireEvent.click(manageBtn);

    await waitFor(() => {
      expect(screen.getByText('On-Demand Maintenance')).toBeInTheDocument();
      expect(screen.getByText('Scheduled Maintenance Windows')).toBeInTheDocument();
    });
  });

  it('clears on-demand maintenance directly from the main rules tab banner', async () => {
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T15:00:00Z',
      schedule_name: null,
      on_demand_until: '2026-09-26T15:00:00Z',
      schedules: [],
    }));
    const setMaintSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [],
    }));

    render(<AlertsPanel />);

    await waitFor(() => {
      expect(screen.getByText('Maintenance Window Active')).toBeInTheDocument();
    });

    const clearBtn = screen.getByRole('button', { name: 'Clear' });
    fireEvent.click(clearBtn);

    // Confirm in modal
    await waitFor(() => {
      expect(screen.getByText('Clear All Maintenance Sessions')).toBeInTheDocument();
    });
    const confirmBtn = screen.getByRole('button', { name: 'Clear All Sessions' });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(setMaintSpy).toHaveBeenCalledWith(null);
      expect(screen.queryByText('Maintenance Window Active')).toBeNull();
    });
  });

  it('switches to maintenance sub-tab and renders on-demand controls and presets', async () => {
    const setMaintSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T12:00:00Z',
      on_demand_until: '2026-09-26T12:00:00Z',
      schedules: [],
    }));

    render(<AlertsPanel />);

    // Switch to maintenance sub-tab
    const maintTabBtn = screen.getByRole('button', { name: /Maintenance/i });
    fireEvent.click(maintTabBtn);

    await waitFor(() => {
      expect(screen.getByText('On-Demand Maintenance')).toBeInTheDocument();
      expect(screen.getByText('Scheduled Maintenance Windows')).toBeInTheDocument();
      expect(screen.getByText('Inactive')).toBeInTheDocument();
    });

    // Click +1h preset
    const preset1hBtn = screen.getByRole('button', { name: '1 Hour' });
    fireEvent.click(preset1hBtn);

    await waitFor(() => {
      expect(setMaintSpy).toHaveBeenCalled();
      expect(screen.getAllByText('Active').length).toBeGreaterThan(0);
    });
  });

  it('submits custom datetime for on-demand maintenance on the maintenance sub-tab', async () => {
    const setMaintSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T18:00:00Z',
      on_demand_until: '2026-09-26T18:00:00Z',
      schedules: [],
    }));

    render(<AlertsPanel />);

    const maintTabBtn = screen.getByRole('button', { name: /Maintenance/i });
    fireEvent.click(maintTabBtn);

    await waitFor(() => {
      expect(screen.getByText('On-Demand Maintenance')).toBeInTheDocument();
    });

    const dateInput = screen.getByLabelText(/Maintenance window end time/);
    fireEvent.change(dateInput, { target: { value: '2026-09-26T18:00' } });

    const setWindowBtn = screen.getByRole('button', { name: 'Set Window' });
    fireEvent.click(setWindowBtn);

    await waitFor(() => {
      expect(setMaintSpy).toHaveBeenCalled();
      expect(screen.getAllByText('Active').length).toBeGreaterThan(0);
    });
  });

  it('tells the History tip the log retention from the settings', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue({ server_timezone: 'UTC', retention_days: 7 } as SettingsResponseData);
    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /^History/i }));
    await waitFor(() => expect(helpText('History')).toContain('Kept for the log retention period (7 days).'));
  });

  it('reads the specific end time on the server clock and names the zone', async () => {
    // The runner is in UTC; the server is four hours behind it in September
    vi.spyOn(settingsApi, 'getCachedServerTimezone').mockReturnValue('America/New_York');
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue({ server_timezone: 'America/New_York' } as SettingsResponseData);
    const setMaintSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T22:00:00Z',
      on_demand_until: '2026-09-26T22:00:00Z',
      schedules: [],
    }));

    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));
    await waitFor(() => {
      expect(screen.getByText('On-Demand Maintenance')).toBeInTheDocument();
    });

    expect(screen.getByText('(America/New_York)')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Maintenance window end time (America/New_York)'), {
      target: { value: '2026-09-26T18:00' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Set Window' }));

    await waitFor(() => {
      expect(setMaintSpy).toHaveBeenCalled();
    });
    expect(setMaintSpy.mock.calls[0][0]).toBe('2026-09-26T22:00:00.000Z');
  });

  it('saves the weekday chosen for a weekly schedule', async () => {
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null, schedules: [] }));
    const updateSchedulesSpy = vi
      .spyOn(alertsApi, 'updateMaintenanceSchedules')
      .mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null, schedules: [] }));

    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));
    fireEvent.click(await screen.findByRole('button', { name: 'Add Schedule' }));
    fireEvent.change(screen.getByLabelText('Schedule Name'), { target: { value: 'Patch Wednesday' } });

    const day = screen.getByLabelText('Day of the Week');
    expect(shownValue(day)).toBe('Sunday');
    chooseOption(day, 'Wednesday');
    expect(shownValue(day)).toBe('Wednesday');
    fireEvent.click(screen.getByRole('button', { name: 'Create Schedule' }));

    await waitFor(() => {
      expect(updateSchedulesSpy).toHaveBeenCalledWith([
        expect.objectContaining({ name: 'Patch Wednesday', recurrence: 'weekly', day_of_week: 3 }),
      ]);
    });
  });

  it('manages recurring maintenance schedules (add, toggle, delete)', async () => {
    const mockSched = makeMaintenanceSchedule({
      id: 'sched_1',
      name: 'Sunday System Backup',
      recurrence: 'weekly' as const,
      start_time: '02:00',
      duration_minutes: 60,
      day_of_week: 0,
      enabled: true,
      is_active: false,
    });

    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [mockSched],
    }));

    const updateSchedulesSpy = vi.spyOn(alertsApi, 'updateMaintenanceSchedules').mockResolvedValue(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [makeMaintenanceSchedule({ ...mockSched, enabled: false })],
    }));

    render(<AlertsPanel />);

    const maintTabBtn = screen.getByRole('button', { name: /Maintenance/i });
    fireEvent.click(maintTabBtn);

    await waitFor(() => {
      expect(screen.getByText('Sunday System Backup')).toBeInTheDocument();
      expect(screen.getByText('Weekly on Sunday at 02:00')).toBeInTheDocument();
      expect(screen.getByText('60 min')).toBeInTheDocument();
    });

    // Toggle enabled button
    const toggleBtn = screen.getByRole('button', { name: 'Enabled' });
    fireEvent.click(toggleBtn);

    await waitFor(() => {
      expect(updateSchedulesSpy).toHaveBeenCalledWith([
        expect.objectContaining({ id: 'sched_1', enabled: false }),
      ]);
    });

    // Add schedule modal
    const addBtn = screen.getByRole('button', { name: 'Add Schedule' });
    fireEvent.click(addBtn);

    expect(screen.getByRole('heading', { name: 'Add Maintenance Schedule' })).toBeInTheDocument();

    const nameInput = screen.getByLabelText('Schedule Name');
    fireEvent.change(nameInput, { target: { value: 'Daily Patching' } });

    const dailyBtn = screen.getByRole('button', { name: 'Daily' });
    fireEvent.click(dailyBtn);

    updateSchedulesSpy.mockResolvedValueOnce(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [
        mockSched,
        makeMaintenanceSchedule({
          id: 'sched_2',
          name: 'Daily Patching',
          recurrence: 'daily',
          start_time: '02:00',
          duration_minutes: 60,
          enabled: true,
        }),
      ],
    }));

    const saveBtn = screen.getByRole('button', { name: 'Create Schedule' });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(updateSchedulesSpy).toHaveBeenCalled();
    });

    // Delete schedule
    const deleteBtn = screen.getByLabelText('Delete Sunday System Backup');
    fireEvent.click(deleteBtn);

    expect(screen.getByRole('heading', { name: 'Delete Maintenance Schedule' })).toBeInTheDocument();

    updateSchedulesSpy.mockResolvedValueOnce(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [],
    }));

    const confirmDeleteBtn = screen.getByRole('button', { name: 'Delete Schedule' });
    fireEvent.click(confirmDeleteBtn);

    await waitFor(() => {
      expect(updateSchedulesSpy).toHaveBeenCalled();
    });
  });

  it('renders maintenance schedules with non-horizontal scrolling card layout on mobile viewports', async () => {
    const mockSched = makeMaintenanceSchedule({
      id: 'sched_mobile',
      name: 'Mobile Backup Window',
      recurrence: 'daily' as const,
      start_time: '04:00',
      duration_minutes: 30,
      enabled: true,
      is_active: false,
    });

    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [mockSched],
    }));

    render(<AlertsPanel />);

    const maintTabBtn = screen.getByRole('button', { name: /Maintenance/i });
    fireEvent.click(maintTabBtn);

    await waitFor(() => {
      expect(screen.getByText('Mobile Backup Window')).toBeInTheDocument();
      expect(screen.getByText('Daily at 04:00')).toBeInTheDocument();
      expect(screen.getByText('30 min')).toBeInTheDocument();
    });

    // Ensure the container does not use overflow-x-auto
    const scrollContainer = screen.getByText('Mobile Backup Window').closest('.overflow-x-auto');
    expect(scrollContainer).toBeNull();
  });

  it('renders advisory banner when alert rules exist but no notification channels are configured', async () => {
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue([]);
    const onNavigateToSettings = vi.fn();

    render(<AlertsPanel onNavigateToSettings={onNavigateToSettings} />);

    await waitFor(() => {
      expect(screen.getByText('No notification targets')).toBeInTheDocument();
    });

    expect(
      screen.getByText('Alerts are kept in History only.')
    ).toBeInTheDocument();

    const configureBtn = screen.getByRole('button', { name: /Configure in Settings/i });
    expect(configureBtn).toBeInTheDocument();

    fireEvent.click(configureBtn);
    expect(onNavigateToSettings).toHaveBeenCalled();
  });

  describe('reordering and history paging', () => {
    const makeRule = (id: number, name: string): AlertRule => ({ ...mockRules[0], id, name, display_order: id });
    const ruleOrder = () =>
      screen
        .getAllByLabelText(/Move rule \d+ up/)
        .map((el) => Number(el.getAttribute('aria-label')!.match(/\d+/)![0]));

    it('sends reorder requests one at a time and ends on the last move', async () => {
      const rules = [makeRule(1, 'Rule A'), makeRule(2, 'Rule B'), makeRule(3, 'Rule C')];
      vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(rules);
      const resolvers: Array<(r: AlertRule[]) => void> = [];
      const reorderSpy = vi.spyOn(alertsApi, 'reorderAlertRules').mockImplementation(
        () => new Promise<AlertRule[]>((resolve) => resolvers.push(resolve))
      );

      render(<AlertsPanel />);
      await waitFor(() => expect(screen.getByText('Rule A')).toBeInTheDocument());

      fireEvent.click(screen.getByLabelText('Move rule 1 down'));
      expect(ruleOrder()).toEqual([2, 1, 3]);
      fireEvent.click(screen.getByLabelText('Move rule 1 down'));
      expect(ruleOrder()).toEqual([2, 3, 1]);

      // Only one request is in flight at a time
      expect(reorderSpy).toHaveBeenCalledTimes(1);
      expect(reorderSpy).toHaveBeenLastCalledWith([2, 1, 3]);

      await act(async () => {
        resolvers[0]([rules[1], rules[0], rules[2]]);
      });
      await waitFor(() => expect(reorderSpy).toHaveBeenCalledTimes(2));
      expect(reorderSpy).toHaveBeenLastCalledWith([2, 3, 1]);
      // The older server response must not overwrite the newer optimistic order
      expect(ruleOrder()).toEqual([2, 3, 1]);

      await act(async () => {
        resolvers[1]([rules[1], rules[2], rules[0]]);
      });
      expect(ruleOrder()).toEqual([2, 3, 1]);
    });

    it('rolls back to the last server-confirmed order when a reorder fails', async () => {
      const rules = [makeRule(1, 'Rule A'), makeRule(2, 'Rule B'), makeRule(3, 'Rule C')];
      vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(rules);
      const calls: Array<{ resolve: (r: AlertRule[]) => void; reject: (e: Error) => void }> = [];
      const reorderSpy = vi.spyOn(alertsApi, 'reorderAlertRules').mockImplementation(
        () => new Promise<AlertRule[]>((resolve, reject) => calls.push({ resolve, reject }))
      );

      render(<AlertsPanel />);
      await waitFor(() => expect(screen.getByText('Rule A')).toBeInTheDocument());

      fireEvent.click(screen.getByLabelText('Move rule 1 down'));
      fireEvent.click(screen.getByLabelText('Move rule 1 down'));
      expect(ruleOrder()).toEqual([2, 3, 1]);

      await act(async () => {
        calls[0].reject(new Error('boom'));
      });
      await waitFor(() => expect(ruleOrder()).toEqual([1, 2, 3]));
      expect(reorderSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByText('boom')).toBeInTheDocument();
    });

    it('clears the dragged row state when a drag ends outside a row', async () => {
      const rules = [makeRule(1, 'Rule A'), makeRule(2, 'Rule B')];
      vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(rules);
      render(<AlertsPanel />);
      await waitFor(() => expect(screen.getByText('Rule A')).toBeInTheDocument());

      const row = screen.getByText('Rule A').closest('[draggable="true"]') as HTMLElement;
      fireEvent.dragStart(row, { dataTransfer: { setData: vi.fn(), effectAllowed: '' } });
      expect(row.className).toContain('opacity-40');
      fireEvent.dragEnd(row);
      expect(row.className).not.toContain('opacity-40');
    });

    it('moves a dragged rule to the row it is dropped on, and a drop on itself sends nothing', async () => {
      const rules = [makeRule(1, 'Rule A'), makeRule(2, 'Rule B'), makeRule(3, 'Rule C')];
      vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(rules);
      const reorderSpy = vi
        .spyOn(alertsApi, 'reorderAlertRules')
        .mockImplementation(async (ids: number[]) => ids.map((id) => rules.find((r) => r.id === id)!));
      const dataTransfer = { setData: vi.fn(), effectAllowed: '', dropEffect: '' };
      const rowOf = (name: string) => screen.getByText(name).closest('[draggable="true"]') as HTMLElement;

      render(<AlertsPanel />);
      await waitFor(() => expect(screen.getByText('Rule C')).toBeInTheDocument());

      fireEvent.dragStart(rowOf('Rule A'), { dataTransfer });
      fireEvent.drop(rowOf('Rule A'), { dataTransfer });
      expect(reorderSpy).not.toHaveBeenCalled();

      fireEvent.dragStart(rowOf('Rule A'), { dataTransfer });
      fireEvent.dragOver(rowOf('Rule C'), { dataTransfer });
      fireEvent.drop(rowOf('Rule C'), { dataTransfer });
      await waitFor(() => expect(reorderSpy).toHaveBeenCalledWith([2, 3, 1]));
      expect(ruleOrder()).toEqual([2, 3, 1]);
      expect(rowOf('Rule A').className).not.toContain('opacity-40');
    });

    it('keeps the drop rules badge at its loaded count while the Drop Rules tab loads', async () => {
      render(<AlertsPanel />);
      await waitFor(() => {
        expect(screen.getByRole('button', { name: /Drop Rules.*1\s*\/\s*2/i })).toBeInTheDocument();
      });

      let resolveDrops: (r: typeof mockDropRules) => void = () => {};
      vi.spyOn(dropRulesApi, 'fetchDropRules').mockImplementation(
        () => new Promise((resolve) => { resolveDrops = resolve; })
      );
      fireEvent.click(screen.getByRole('button', { name: /Drop Rules/i }));
      await waitFor(() => expect(dropRulesApi.fetchDropRules).toHaveBeenCalled());

      expect(screen.queryByRole('button', { name: /Drop Rules.*0\s*\/\s*0/i })).toBeNull();
      expect(screen.getByRole('button', { name: /Drop Rules.*1\s*\/\s*2/i })).toBeInTheDocument();
      await act(async () => {
        resolveDrops(mockDropRules);
      });
      expect(screen.getByRole('button', { name: /Drop Rules.*1\s*\/\s*2/i })).toBeInTheDocument();
    });

    it('steps back a page when deleting the only row on the last history page', async () => {
      const item = (id: number) => ({ ...mockHistory.items[0], id, rule_name: `Rule ${id}` });
      const page1 = { items: [item(1)], total: 51, limit: 50, offset: 0 };
      const page2 = { items: [item(2)], total: 51, limit: 50, offset: 50 };
      const afterDelete = { items: [item(1)], total: 50, limit: 50, offset: 0 };
      let deleted = false;
      const fetchSpy = vi.spyOn(alertsApi, 'fetchAlertHistory').mockImplementation(async (_limit, offset) => {
        if (deleted) {
          // The server only has 50 rows now, so offset 50 is an empty page
          return offset ? { items: [], total: 50, limit: 50, offset: offset ?? 0 } : afterDelete;
        }
        return offset ? page2 : page1;
      });
      vi.spyOn(alertsApi, 'deleteAlertHistoryItem').mockImplementation(async () => {
        deleted = true;
        return { status: 'ok' };
      });
      render(<AlertsPanel />);
      fireEvent.click(screen.getByRole('button', { name: /^History/i }));
      await waitFor(() => expect(screen.getByText('Rule 1')).toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
      await waitFor(() => expect(screen.getByText('Rule 2')).toBeInTheDocument());

      fireEvent.click(screen.getByLabelText('Delete record 2'));
      fireEvent.click(await screen.findByRole('button', { name: 'Delete Record' }));

      await waitFor(() => expect(screen.getByText('Rule 1')).toBeInTheDocument());
      expect(screen.queryByText('Rule 2')).toBeNull();
      expect(fetchSpy).toHaveBeenLastCalledWith(50, 0);
    });
  });
});




describe('AlertsPanel maintenance end-time presets', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    window.history.pushState(null, '', '/operations/rules');
    vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(mockRules);
    vi.spyOn(alertsApi, 'fetchAlertPresets').mockResolvedValue(mockPresets);
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue(mockHistory);
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue(mockChannels);
    vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue(mockDropRules);
  });

  it('labels the presets as an end time from now and shows no +1h buttons while no window is active', async () => {
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));

    expect(await screen.findByText('Set end time from now')).toBeInTheDocument();
    for (const label of ['1 Hour', '4 Hours', '8 Hours', '24 Hours']) {
      expect(screen.getByRole('button', { name: label })).toBeInTheDocument();
    }
    expect(screen.queryAllByRole('button', { name: /^\+1h: extend session/ })).toHaveLength(0);
  });

  it('sets the preset end time from now', async () => {
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
    const setSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2099-01-01T00:00:00Z',
      on_demand_until: '2099-01-01T00:00:00Z',
    }));
    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));
    const before = Date.now();
    fireEvent.click(await screen.findByRole('button', { name: '4 Hours' }));

    await waitFor(() => expect(setSpy).toHaveBeenCalledTimes(1));
    const sent = new Date(setSpy.mock.calls[0][0] as string).getTime();
    expect(sent).toBeGreaterThanOrEqual(before + 4 * 3600 * 1000);
    expect(sent).toBeLessThan(Date.now() + 4 * 3600 * 1000 + 1000);
  });

  it('extends only the session whose +1h is clicked, and labels the presets as a new window', async () => {
    const uiEnd = new Date(Date.now() + 2 * 3600 * 1000).toISOString();
    const apiEnd = new Date(Date.now() + 5 * 3600 * 1000).toISOString();
    const sessions = [
      makeMaintenanceSessionDetail({ session_id: 'ui-1', reason: 'Web Console', log_handling: 'silence_alerts', initiated_by: 'web_ui', expires_at: uiEnd }),
      makeMaintenanceSessionDetail({ session_id: 'api-1', reason: 'Nightly backup', log_handling: 'silence_alerts', initiated_by: 'api_token', expires_at: apiEnd }),
    ];
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: apiEnd,
      sessions,
      active_sessions_count: 2,
    }));
    const extendedEnd = new Date(new Date(uiEnd).getTime() + 3600 * 1000).toISOString();
    const extendSpy = vi.spyOn(alertsApi, 'extendMaintenanceSession').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: apiEnd,
      sessions: [makeMaintenanceSessionDetail({ ...sessions[0], expires_at: extendedEnd }), sessions[1]],
      active_sessions_count: 2,
    }));
    const setSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow');
    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));

    expect(await screen.findByText('Start a new window')).toBeInTheDocument();
    const extendButtons = await screen.findAllByRole('button', { name: /^\+1h: extend session/ });
    expect(extendButtons).toHaveLength(2);
    expect(extendButtons.map((b) => b.textContent)).toEqual(['+1h', '+1h']);

    fireEvent.click(screen.getByRole('button', { name: '+1h: extend session Web Console by one hour' }));

    await waitFor(() => expect(extendSpy).toHaveBeenCalledWith('ui-1', 60));
    expect(setSpy).not.toHaveBeenCalled();
    expect(await screen.findByText(/Session extended until/)).toBeInTheDocument();
  });
});

describe('AlertsPanel hand-offs', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.history.pushState(null, '', '/rules/rules');
    vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue([{ ...mockRules[0], window_seconds: 1800 }]);
    vi.spyOn(alertsApi, 'fetchAlertPresets').mockResolvedValue(mockPresets);
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue(mockHistory);
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue(mockChannels);
    vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue(mockDropRules);
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({ sources: [], apps: ['nginx', 'sshd'], host_to_apps: {}, app_to_hosts: {} }));
  });

  it('opens the Console from the incident with the loaded rule window', async () => {
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue({
      ...mockHistory,
      items: [makeAlertHistoryItem({ ...mockHistory.items[0], source_alias: 'bastion', app_name: 'sshd' })],
    });
    render(<AlertsPanel />);
    await screen.findByText('SSH Brute-Force Detection');
    fireEvent.click(screen.getByRole('button', { name: /^History/i }));
    await screen.findByText('Target / Rule');
    fireEvent.click(await screen.findByText('SSH Brute-Force Detection'));
    const link = await screen.findByRole('link', { name: 'Inspect in Console' });
    const params = new URL(link.getAttribute('href') || '', 'http://localhost').searchParams;
    // 30-minute rule window is longer than the 1-minute minimum
    expect(params.get('time')).toBe('2026-09-18T09:30:00.000Z');
    expect(params.get('to')).toBe('2026-09-18T10:01:00.000Z');
    expect(params.get('source')).toBe('bastion');
  });
});

describe('AlertsPanel schedule edits, stopping a session and clearing history', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    window.history.pushState(null, '', '/operations/rules');
    vi.spyOn(alertsApi, 'fetchAlertRules').mockResolvedValue(mockRules);
    vi.spyOn(alertsApi, 'fetchAlertPresets').mockResolvedValue(mockPresets);
    vi.spyOn(alertsApi, 'fetchAlertHistory').mockResolvedValue(mockHistory);
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue(mockChannels);
    vi.spyOn(dropRulesApi, 'fetchDropRules').mockResolvedValue(mockDropRules);
  });

  it('edits a schedule in place from its current values', async () => {
    const sched = makeMaintenanceSchedule({
      id: 'sched_1',
      name: 'Sunday System Backup',
      recurrence: 'weekly' as const,
      start_time: '02:00',
      duration_minutes: 60,
      day_of_week: 0,
      enabled: true,
      is_active: false,
    });
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null, schedules: [sched] }));
    const updateSpy = vi.spyOn(alertsApi, 'updateMaintenanceSchedules').mockResolvedValue(makeMaintenanceWindowResponse({
      active: false,
      until: null,
      schedules: [makeMaintenanceSchedule({ ...sched, name: 'Monthly Backup', recurrence: 'monthly', day_of_month: 15 })],
    }));
    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));

    fireEvent.click(await screen.findByRole('button', { name: 'Edit Sunday System Backup' }));
    expect(screen.getByRole('heading', { name: 'Edit Maintenance Schedule' })).toBeInTheDocument();
    expect(screen.getByLabelText('Schedule Name')).toHaveValue('Sunday System Backup');
    expect(screen.getByLabelText('Duration in minutes')).toHaveValue(60);

    fireEvent.change(screen.getByLabelText('Schedule Name'), { target: { value: 'Monthly Backup' } });
    fireEvent.click(screen.getByRole('button', { name: 'Monthly' }));
    fireEvent.change(screen.getByLabelText('Day of the Month'), { target: { value: '15' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));

    await waitFor(() =>
      expect(updateSpy).toHaveBeenCalledWith([
        expect.objectContaining({
          id: 'sched_1',
          name: 'Monthly Backup',
          recurrence: 'monthly',
          day_of_month: 15,
          day_of_week: null,
          start_time: '02:00',
          duration_minutes: 60,
        }),
      ])
    );
    expect(await screen.findByText('Schedule "Monthly Backup" updated successfully.')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Edit Maintenance Schedule' })).toBeNull();
  });

  it('stops one session and refreshes the history', async () => {
    const end = new Date(Date.now() + 2 * 3600 * 1000).toISOString();
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: end,
      sessions: [makeMaintenanceSessionDetail({ session_id: 'ui-1', reason: 'Web Console', log_handling: 'silence_alerts', initiated_by: 'web_ui', expires_at: end })],
      active_sessions_count: 1,
    }));
    const stopSpy = vi.spyOn(alertsApi, 'deleteMaintenanceSession').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null, sessions: [] }));
    render(<AlertsPanel />);
    fireEvent.click(screen.getByRole('button', { name: /Maintenance/i }));
    await waitFor(() => expect(alertsApi.fetchAlertHistory).toHaveBeenCalled());
    const historyCalls = vi.mocked(alertsApi.fetchAlertHistory).mock.calls.length;

    fireEvent.click(await screen.findByRole('button', { name: 'Stop Session' }));

    await waitFor(() => expect(stopSpy).toHaveBeenCalledWith('ui-1'));
    expect(await screen.findByText('Maintenance session terminated.')).toBeInTheDocument();
    expect(vi.mocked(alertsApi.fetchAlertHistory).mock.calls.length).toBeGreaterThan(historyCalls);
  });

  it('clears all history after the question is confirmed', async () => {
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
    const clearSpy = vi.spyOn(alertsApi, 'clearAlertHistory').mockResolvedValue({ status: 'ok' });
    window.history.pushState(null, '', '/rules/history');
    render(<AlertsPanel />);
    expect((await screen.findAllByText('SSH Brute-Force Detection')).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: /Clear All/ }));
    expect(screen.getByRole('dialog', { name: 'Clear All Alert History' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear All History' }));

    await waitFor(() => expect(clearSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('All alert history records cleared.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('orders Operations sub-tabs flat with History last and no group headings', async () => {
    render(<AlertsPanel />);
    const nav = await screen.findByRole('navigation', { name: 'Operations sections' });
    // The full label: the first span not hidden from screen readers (the phone's short label is).
    const labels = Array.from(nav.querySelectorAll('button')).map(
      (b) => b.querySelector('span:not([aria-hidden])')?.textContent
    );
    // The rule tabs in the order a log meets the rules
    expect(labels).toEqual(['Severity Rules', 'Drop Rules', 'Alert Rules', 'Maintenance', 'History']);
    // Sub-tabs are listed flat with no group headings (matching Storage and Settings)
    expect(nav.querySelectorAll(':scope > div')).toHaveLength(0);
  });

  it('opens on the first sub-tab at /operations', async () => {
    window.history.pushState(null, '', '/operations');
    render(<AlertsPanel />);
    const nav = await screen.findByRole('navigation', { name: 'Operations sections' });
    await act(async () => {});
    expect(nav.querySelector('button')).toHaveAttribute('aria-current', 'page');
    expect(nav.querySelector('[aria-current="page"]')).toHaveTextContent('Severity Rules');
  });
});

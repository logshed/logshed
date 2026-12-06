import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react';
import { IncidentHistoryDetail } from '../components/alerts/IncidentHistoryDetail.tsx';
import { AlertHistoryItem } from '../types.ts';
import { parseFiltersFromUrl } from '../utils/filters.ts';
import * as alertsApi from '../api/alerts.ts';
import * as aiApi from '../api/ai.ts';
import { makeSystemSettings } from './apiFixtures.ts';
import * as settingsApi from '../api/settings.ts';
import * as clipboardModule from '../utils/clipboard.ts';
import { buildFullEnvelope } from '../utils/aiPrompt.ts';
import { setBrowserTimeZone } from './browserTimeZone.ts';
import { makeAlertHistoryItem } from './apiFixtures.ts';
import { getByTooltip } from './tooltipQueries.ts';

describe('IncidentHistoryDetail Component', () => {
  it('renders daily digest and hides link to LogShed from history view', () => {
    const digestItem: AlertHistoryItem = makeAlertHistoryItem({
      id: 1,
      rule_id: null,
      rule_name: 'Daily Digest',
      channel_id: 10,
      trigger_count: 5000,
      sample_log: 'Top error entity: api-service (42 errors)',
      incident_summary: `### 24-Hour Analytical Rollup
- **Total Logs Ingested:** 5,000
- **System Storage Delta:** +1.2 MB

### Top Apps / Hosts with Errors or Above
- **api-service**: 42 events

### Top Logging Services
- **frontend**: 1,000 logs

[Link to LogShed (digest filters applied)](http://localhost:8000/?time=2026-09-30T08%3A18%3A32.480Z&severity=3)`,
      ai_enrichment: false,
      ai_model: null,
      ai_audit_id: null,
      triggered_at: '2026-10-06T14:38:53Z',
    });

    render(<IncidentHistoryDetail item={digestItem} channelName="Homelab Discord" />);

    // Daily digest title and metrics are rendered
    expect(screen.getByText('Daily Digest Rollup Report')).toBeInTheDocument();
    expect(screen.getByText('(5,000 matching logs)')).toBeInTheDocument();
    expect(screen.getByText('Homelab Discord')).toBeInTheDocument();

    // The analytical content is rendered
    expect(screen.getByText(/24-Hour Analytical Rollup/i)).toBeInTheDocument();
    expect(screen.getByText(/api-service/i)).toBeInTheDocument();

    // The link to LogShed must be hidden in the history detail view
    expect(screen.queryByText(/Link to LogShed \(digest filters applied\)/i)).toBeNull();
    expect(screen.queryByRole('link', { name: /Link to LogShed/i })).toBeNull();
  });

  it('renders standard alert rule summary without modifying markdown links', () => {
    const alertItem: AlertHistoryItem = makeAlertHistoryItem({
      id: 2,
      rule_id: 5,
      rule_name: 'Database Connection Failures',
      channel_id: 10,
      trigger_count: 3,
      sample_log: 'FATAL: database connection lost',
      incident_summary: 'See documentation at [Internal Wiki](http://wiki.local/troubleshoot) for assistance.',
      ai_enrichment: false,
      ai_model: null,
      ai_audit_id: null,
      triggered_at: '2026-10-06T14:38:53Z',
    });

    render(<IncidentHistoryDetail item={alertItem} channelName="Homelab Discord" />);

    expect(screen.getByText(/See documentation at/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Internal Wiki/i })).toHaveAttribute(
      'href',
      'http://wiki.local/troubleshoot'
    );
  });
});

describe('IncidentHistoryDetail "Inspect in Console"', () => {
  const ruleAlert: AlertHistoryItem = makeAlertHistoryItem({
    id: 3,
    rule_id: 7,
    rule_name: 'Disk errors',
    channel_id: null,
    trigger_count: 4,
    sample_log: 'I/O error on /dev/sda1',
    incident_summary: null,
    ai_enrichment: false,
    ai_model: null,
    ai_audit_id: null,
    triggered_at: '2026-10-13T10:00:00Z',
    source_alias: 'nas-01',
    app_name: 'kernel',
  });

  const paramsOf = (el: HTMLElement) => new URL(el.getAttribute('href') || '', 'http://localhost').searchParams;

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState(null, '', '/');
  });

  it('opens the Console from 1 minute before to 1 minute after the alert when the rule is not loaded', () => {
    render(<IncidentHistoryDetail item={ruleAlert} />);
    const link = screen.getByRole('link', { name: 'Inspect in Console' });
    const params = paramsOf(link);
    expect(new URL(link.getAttribute('href') || '', 'http://localhost').pathname).toBe('/');
    expect(params.get('source')).toBe('nas-01');
    expect(params.get('time')).toBe('2026-10-13T09:59:00.000Z');
    expect(params.get('to')).toBe('2026-10-13T10:01:00.000Z');
    // Host-wide by default
    expect(params.has('app')).toBe(false);
  });

  it('points the Console at the log that triggered the alert when it was recorded', () => {
    const { rerender } = render(<IncidentHistoryDetail item={{ ...ruleAlert, sample_log_id: 4321 }} />);
    expect(paramsOf(screen.getByRole('link', { name: 'Inspect in Console' })).get('focus')).toBe('4321');
    expect(paramsOf(screen.getByRole('link', { name: 'Same app only' })).get('focus')).toBe('4321');
    // Alerts recorded without it open the same range with nothing to focus
    rerender(<IncidentHistoryDetail item={{ ...ruleAlert, sample_log_id: null }} />);
    expect(paramsOf(screen.getByRole('link', { name: 'Inspect in Console' })).has('focus')).toBe(false);
  });

  it('starts at the rule window when it is longer than 1 minute, and never less than 1 minute', () => {
    const { rerender } = render(<IncidentHistoryDetail item={ruleAlert} ruleWindowSeconds={3600} />);
    expect(paramsOf(screen.getByRole('link', { name: 'Inspect in Console' })).get('time')).toBe('2026-10-13T09:00:00.000Z');
    rerender(<IncidentHistoryDetail item={ruleAlert} ruleWindowSeconds={30} />);
    expect(paramsOf(screen.getByRole('link', { name: 'Inspect in Console' })).get('time')).toBe('2026-10-13T09:59:00.000Z');
  });

  it('offers "Same app only", which adds the app filter', () => {
    render(<IncidentHistoryDetail item={ruleAlert} />);
    const params = paramsOf(screen.getByRole('link', { name: 'Same app only' }));
    expect(params.get('app')).toBe('kernel');
    expect(params.get('source')).toBe('nas-01');
    expect(params.get('time')).toBe('2026-10-13T09:59:00.000Z');
  });

  it('leaves out source and "Same app only" when the item has no source or app', () => {
    render(<IncidentHistoryDetail item={{ ...ruleAlert, source_alias: null, app_name: null }} />);
    const params = paramsOf(screen.getByRole('link', { name: 'Inspect in Console' }));
    expect(params.has('source')).toBe(false);
    expect(screen.queryByRole('link', { name: 'Same app only' })).toBeNull();
  });

  it('shows a smaller link next to the triggering log snippet', () => {
    render(<IncidentHistoryDetail item={ruleAlert} />);
    const snippetLink = screen.getByRole('link', { name: 'View in Console' });
    expect(snippetLink.getAttribute('href')).toBe(
      screen.getByRole('link', { name: 'Inspect in Console' }).getAttribute('href')
    );
  });

  it('switches to the Console with an SPA navigation on a plain click', () => {
    const popstate = vi.fn();
    window.addEventListener('popstate', popstate);
    render(<IncidentHistoryDetail item={ruleAlert} />);
    fireEvent.click(screen.getByRole('link', { name: 'Same app only' }));
    window.removeEventListener('popstate', popstate);
    expect(popstate).toHaveBeenCalled();
    expect(window.location.pathname).toBe('/');
    const filters = parseFiltersFromUrl();
    expect(filters.sources).toEqual(['nas-01']);
    expect(filters.apps).toEqual(['kernel']);
    expect(filters.from).toBe('2026-10-13T09:59:00.000Z');
    expect(filters.to).toBe('2026-10-13T10:01:00.000Z');
  });

  it('uses UTC times that parseFiltersFromUrl reads, whatever the browser and server time zones', () => {
    const restoreTimeZone = setBrowserTimeZone('America/New_York');
    vi.spyOn(settingsApi, 'getCachedServerTimezone').mockReturnValue('Pacific/Kiritimati');
    try {
      // Stored without a zone suffix: the backend writes UTC
      render(<IncidentHistoryDetail item={{ ...ruleAlert, triggered_at: '2026-10-13 23:30:00' }} />);
      fireEvent.click(screen.getByRole('link', { name: 'Inspect in Console' }));
      const filters = parseFiltersFromUrl();
      expect(filters.from).toBe('2026-10-13T23:29:00.000Z');
      expect(filters.to).toBe('2026-10-13T23:31:00.000Z');
    } finally {
      restoreTimeZone();
    }
  });

  it('hides the Console links for Daily Digest, On-Demand and maintenance items', () => {
    const { rerender } = render(
      <IncidentHistoryDetail item={{ ...ruleAlert, rule_id: null, rule_name: 'Daily Digest' }} />
    );
    expect(screen.queryByRole('link', { name: 'Inspect in Console' })).toBeNull();
    rerender(
      <IncidentHistoryDetail
        item={{ ...ruleAlert, rule_id: null, rule_name: 'On-Demand Analysis', sample_log: null, ai_audit_id: 4 }}
      />
    );
    expect(screen.queryByRole('link', { name: 'Inspect in Console' })).toBeNull();
    rerender(
      <IncidentHistoryDetail
        item={{ ...ruleAlert, rule_id: null, rule_name: 'Maintenance Window', maintenance_session_id: 's1', maintenance_started_at: '2026-10-13T10:00:00Z' } as AlertHistoryItem}
      />
    );
    expect(screen.queryByRole('link', { name: 'Inspect in Console' })).toBeNull();
  });

  it('hides the Console links when the trigger time cannot be read', () => {
    render(<IncidentHistoryDetail item={{ ...ruleAlert, triggered_at: '' }} />);
    expect(screen.queryByRole('link', { name: 'Inspect in Console' })).toBeNull();
  });
});

describe('IncidentHistoryDetail copy buttons', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const item: AlertHistoryItem = makeAlertHistoryItem({
    id: 7,
    rule_id: 3,
    rule_name: 'Disk errors',
    channel_id: null,
    trigger_count: 4,
    sample_log: 'kernel: I/O error, dev sda, sector 1234',
    incident_summary: 'Disk errors on nas',
    ai_enrichment: true,
    ai_model: 'gemini-3.7-flash',
    ai_audit_id: null,
    triggered_at: '2026-10-06T14:38:53Z',
    prompt_sent: 'Analyse these logs',
    system_prompt: 'You are a log analyst.',
  });

  it('copies the triggering log, and the prompt in the view that is shown', async () => {
    const copySpy = vi.spyOn(clipboardModule, 'copyToClipboard').mockResolvedValue(true);
    render(<IncidentHistoryDetail item={item} />);

    await act(async () => {
      fireEvent.click(getByTooltip(document.body, 'Copy triggering log'));
    });
    expect(copySpy).toHaveBeenLastCalledWith('kernel: I/O error, dev sda, sector 1234');

    fireEvent.click(screen.getByText('Expand'));
    await act(async () => {
      fireEvent.click(getByTooltip(document.body, 'Copy prompt'));
    });
    expect(copySpy).toHaveBeenLastCalledWith('Analyse these logs');

    fireEvent.click(screen.getByRole('button', { name: 'Full LLM Prompt' }));
    await act(async () => {
      fireEvent.click(getByTooltip(document.body, 'Copy prompt'));
    });
    expect(copySpy).toHaveBeenLastCalledWith(buildFullEnvelope('You are a log analyst.', 'Analyse these logs'));
  });
});

describe('IncidentHistoryDetail grouped threshold firing', () => {
  it('shows triggering host and app chips and links to Console filtered to that host without AI', () => {
    const groupedItem = makeAlertHistoryItem({
      id: 19,
      rule_id: 5,
      rule_name: 'SSH Brute Force',
      trigger_count: 6,
      sample_log: 'Failed password for root',
      sample_log_id: 88,
      incident_summary: 'Alert triggered on pve-node1 with 6 matching event(s).',
      ai_enrichment: false,
      triggered_at: '2026-10-06T14:38:53Z',
      source_alias: 'pve-node1',
      trigger_host: 'pve-node1',
    });
    render(<IncidentHistoryDetail item={groupedItem} ruleWindowSeconds={300} />);
    expect(screen.getByText('pve-node1')).toBeInTheDocument();
    const consoleLink = screen.getByRole('link', { name: 'Inspect in Console' });
    expect(consoleLink.getAttribute('href')).toContain('source=pve-node1');
    expect(consoleLink.getAttribute('href')).toContain('focus=88');
  });

  it('filters Inspect in Console by app and hides duplicate Same app only for per-app firings without AI', () => {
    const appGrouped = makeAlertHistoryItem({
      id: 20,
      rule_id: 6,
      rule_name: 'Nginx 5xx',
      trigger_count: 5,
      sample_log: '502 Bad Gateway',
      sample_log_id: 91,
      incident_summary: 'Alert triggered on nginx with 5 matching event(s).',
      ai_enrichment: false,
      triggered_at: '2026-10-06T14:38:53Z',
      app_name: 'nginx',
      trigger_app: 'nginx',
    });
    render(<IncidentHistoryDetail item={appGrouped} ruleWindowSeconds={300} />);
    const consoleLink = screen.getByRole('link', { name: 'Inspect in Console' });
    expect(consoleLink.getAttribute('href')).toContain('app=nginx');
    expect(consoleLink.getAttribute('href')).not.toContain('source=');
    expect(screen.queryByRole('link', { name: 'Same app only' })).toBeNull();
  });
});

describe('IncidentHistoryDetail Retry analysis', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const failedAlert = makeAlertHistoryItem({
    id: 42,
    rule_id: 7,
    rule_name: 'DB Errors',
    trigger_count: 4,
    sample_log: 'ERROR connection refused',
    incident_summary: 'AI analysis failed: 503 provider overloaded',
    ai_enrichment: true,
    ai_model: null,
    ai_audit_id: null,
    triggered_at: '2026-12-03T12:00:00Z',
  });

  it('shows Retry analysis only on failed AI rule alerts', () => {
    const { rerender } = render(<IncidentHistoryDetail item={failedAlert} aiEnabled={true} />);
    expect(screen.getByRole('button', { name: 'Retry analysis' })).toBeEnabled();

    // Succeeded AI alert: no button
    rerender(
      <IncidentHistoryDetail
        item={{ ...failedAlert, incident_summary: 'Database restarted.', ai_audit_id: 99 }}
        aiEnabled={true}
      />
    );
    expect(screen.queryByRole('button', { name: 'Retry analysis' })).toBeNull();

    // Non-AI alert: no button
    rerender(
      <IncidentHistoryDetail
        item={{ ...failedAlert, ai_enrichment: false, incident_summary: 'Alert triggered with 4 matching event(s).' }}
        aiEnabled={true}
      />
    );
    expect(screen.queryByRole('button', { name: 'Retry analysis' })).toBeNull();

    // On-demand entry: no button
    rerender(
      <IncidentHistoryDetail
        item={{ ...failedAlert, rule_id: null, rule_name: 'On-Demand Analysis' }}
        aiEnabled={true}
      />
    );
    expect(screen.queryByRole('button', { name: 'Retry analysis' })).toBeNull();
  });

  it('disables Retry analysis with a note when AI is disabled in Settings', () => {
    render(<IncidentHistoryDetail item={failedAlert} aiEnabled={false} />);
    expect(screen.getByRole('button', { name: 'Retry analysis' })).toBeDisabled();
    expect(screen.getByText(/AI features are disabled in Settings/i)).toBeInTheDocument();
  });

  it('calls retryAlertHistoryAi, updates the item, and shows partial-log note when fewer logs were found', async () => {
    const updatedItem = {
      ...failedAlert,
      incident_summary: 'Recovered diagnosis.',
      ai_model: 'gpt-4o-mini',
      ai_audit_id: 101,
    };
    vi.spyOn(alertsApi, 'retryAlertHistoryAi').mockResolvedValue({
      item: updatedItem,
      logs_found: 2,
      logs_expected: 4,
    });
    const onItemUpdated = vi.fn();

    const { rerender } = render(
      <IncidentHistoryDetail item={failedAlert} aiEnabled={true} onItemUpdated={onItemUpdated} />
    );

    fireEvent.click(screen.getByRole('button', { name: 'Retry analysis' }));

    await waitFor(() => expect(onItemUpdated).toHaveBeenCalledWith(updatedItem));
    rerender(<IncidentHistoryDetail item={updatedItem} aiEnabled={true} onItemUpdated={onItemUpdated} />);

    expect(screen.getByText(/Found 2 of 4 triggering logs in storage/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry analysis' })).toBeNull();
  });

  it('shows an error alert and refreshes the item when retry fails', async () => {
    const refreshedItem = {
      ...failedAlert,
      incident_summary: 'AI analysis failed: Request timed out',
    };
    vi.spyOn(alertsApi, 'retryAlertHistoryAi').mockRejectedValue(new Error('AI analysis retry failed: Request timed out'));
    vi.spyOn(alertsApi, 'fetchAlertHistoryItem').mockResolvedValue(refreshedItem);
    const onItemUpdated = vi.fn();

    render(<IncidentHistoryDetail item={failedAlert} aiEnabled={true} onItemUpdated={onItemUpdated} />);

    fireEvent.click(screen.getByRole('button', { name: 'Retry analysis' }));

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('AI analysis retry failed: Request timed out')
    );
    expect(onItemUpdated).toHaveBeenCalledWith(refreshedItem);
  });

  it('lets the user pick a different provider and model before retrying', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(
      makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'openai',
        ai_model: 'gpt-4o-mini',
        ai_providers_config: {
          openai: { ai_api_key: '********', has_api_key: true, ai_model: 'gpt-4o-mini', ai_base_url: '' },
          anthropic: { ai_api_key: '********', has_api_key: true, ai_model: 'claude-sonnet-5-5', ai_base_url: '' },
          gemini: { ai_api_key: '', has_api_key: false, ai_model: 'gemini-3.7-flash', ai_base_url: '' },
        },
      })
    );
    vi.spyOn(aiApi, 'getAiModels').mockImplementation(async (provider) => {
      if (provider === 'anthropic') {
        return {
          provider: 'anthropic',
          has_api_key: true,
          models: [
            { id: 'claude-sonnet-5-5', name: 'Claude Sonnet 5.5', description: null, is_deprecated: false },
            { id: 'claude-haiku-4-5', name: 'Claude Haiku 4.5', description: null, is_deprecated: false },
          ],
          cached_at: null,
          is_live: true,
          error: null,
        };
      }
      return {
        provider: provider || 'openai',
        has_api_key: provider !== 'gemini',
        models: [{ id: 'gpt-4o-mini', name: 'GPT-4o mini', description: null, is_deprecated: false }],
        cached_at: null,
        is_live: true,
        error: null,
      };
    });
    const retrySpy = vi.spyOn(alertsApi, 'retryAlertHistoryAi').mockResolvedValue({
      item: { ...failedAlert, incident_summary: 'Retried with Claude.', ai_model: 'claude-haiku-4-5', ai_audit_id: 202 },
      logs_found: 4,
      logs_expected: 4,
    });

    render(<IncidentHistoryDetail item={failedAlert} aiEnabled={true} />);

    // Wait for settings to initialize the collapsed pill with the current model
    await waitFor(() => expect(screen.getByText('gpt-4o-mini')).toBeInTheDocument());

    // Expand Model & Provider Settings
    fireEvent.click(screen.getByRole('button', { name: /Model & Provider Settings/i }));

    // Switch provider to Anthropic Claude
    const providerTrigger = screen.getByRole('button', { name: /AI Provider/i });
    fireEvent.click(providerTrigger);
    fireEvent.click(screen.getByRole('option', { name: /Anthropic Claude/i }));

    // Wait for Anthropic models to load and pick claude-haiku-4-5
    await waitFor(() => expect(aiApi.getAiModels).toHaveBeenCalledWith('anthropic'));
    const modelTrigger = await screen.findByRole('button', { name: /AI Model/i });
    fireEvent.click(modelTrigger);
    fireEvent.click(await screen.findByRole('option', { name: /claude-haiku-4-5/i }));

    fireEvent.click(screen.getByRole('button', { name: 'Retry analysis' }));

    await waitFor(() =>
      expect(retrySpy).toHaveBeenCalledWith(failedAlert.id, {
        provider: 'anthropic',
        model: 'claude-haiku-4-5',
      })
    );
  });

  it('disables Retry analysis when the chosen provider has no API key configured', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(
      makeSystemSettings({
        ai_enabled: true,
        ai_provider: 'openai',
        ai_model: 'gpt-4o-mini',
        ai_providers_config: {
          openai: { ai_api_key: '********', has_api_key: true, ai_model: 'gpt-4o-mini', ai_base_url: '' },
          gemini: { ai_api_key: '', has_api_key: false, ai_model: 'gemini-3.7-flash', ai_base_url: '' },
        },
      })
    );
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue({
      provider: 'gemini',
      has_api_key: false,
      models: [],
      cached_at: null,
      is_live: false,
      error: null,
    });

    render(<IncidentHistoryDetail item={failedAlert} aiEnabled={true} />);
    await waitFor(() => expect(screen.getByText('gpt-4o-mini')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Model & Provider Settings/i }));
    fireEvent.click(screen.getByRole('button', { name: /AI Provider/i }));
    fireEvent.click(screen.getByRole('option', { name: /Google Gemini/i }));

    await waitFor(() => expect(screen.getByText('Key required')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Retry analysis' })).toBeDisabled();
  });
});

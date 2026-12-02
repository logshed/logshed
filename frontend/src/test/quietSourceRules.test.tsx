import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { AlertRuleModal } from '../components/alerts/AlertRuleModal.tsx';
import { AlertHistoryTab } from '../components/alerts/tabs/AlertHistoryTab.tsx';
import { IncidentHistoryDetail } from '../components/alerts/IncidentHistoryDetail.tsx';
import { SilenceSourcesPanel } from '../components/alerts/SilenceSourcesPanel.tsx';
import * as alertsApi from '../api/alerts.ts';
import { formatSilenceWindow } from '../utils/silenceWindow.ts';
import { chooseOption } from './selectDropdownHelpers.ts';
import { makeAlertHistoryItem, makeAlertRule } from './apiFixtures.ts';

const quietRule = makeAlertRule({
  id: 7, name: 'NAS went quiet', rule_type: 'silence', filter_host: 'nas', window_seconds: 1800, notify_recovery: true,
});

function openForm(ruleToEdit = null as typeof quietRule | null) {
  return render(
    <AlertRuleModal isOpen={true} ruleToEdit={ruleToEdit} channels={[]} availableApps={[]} onClose={vi.fn()} onSuccess={vi.fn()} />
  );
}

describe('quiet-source rule form', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('offers the type and hides what a rule that matches no log has no use for', () => {
    openForm();
    chooseOption(screen.getByLabelText('Rule Type'), 'Quiet Source (No Logs for a While)');
    expect(screen.getByTestId('silence-settings')).toBeInTheDocument();
    // Switching from a 60 s threshold window gives the 30-minute default
    expect(screen.getByLabelText('No Logs For (minutes)')).toHaveValue(30);
    for (const gone of ['Severity Filter (Optional)', 'Match Pattern', 'Cooldown Flap Dampening (seconds)']) {
      expect(screen.queryByLabelText(gone)).toBeNull();
    }
    expect(screen.queryByText('AI Root-Cause Incident Enrichment')).toBeNull();
    expect(screen.queryByTestId('rule-preview')).toBeNull();
    expect(screen.getByTestId('silence-sources')).toBeInTheDocument();
    expect(screen.getByText('Hosts (Optional)')).toBeInTheDocument();
  });

  it('saves the window in seconds, the recovery choice and no pattern, severity or AI', async () => {
    const createSpy = vi.spyOn(alertsApi, 'createAlertRule').mockResolvedValue(quietRule);
    openForm();
    fireEvent.change(screen.getByPlaceholderText('e.g. Critical Auth Failure Spike'), { target: { value: 'Quiet' } });
    fireEvent.change(screen.getByLabelText('Match Pattern'), { target: { value: 'left over' } });
    chooseOption(screen.getByLabelText('Rule Type'), 'Quiet Source (No Logs for a While)');
    fireEvent.change(screen.getByLabelText('No Logs For (minutes)'), { target: { value: '90' } });
    fireEvent.click(screen.getByLabelText('Tell me when logs arrive again'));
    fireEvent.click(screen.getByRole('button', { name: 'Create Rule' }));
    await waitFor(() => expect(createSpy).toHaveBeenCalled());
    expect(createSpy.mock.calls[0][0]).toMatchObject({
      rule_type: 'silence', window_seconds: 5400, notify_recovery: false, match_pattern: null, filter_severity: null, ai_enrichment: false,
    });
  });

  it('refuses a window under 5 minutes or over 7 days', async () => {
    const createSpy = vi.spyOn(alertsApi, 'createAlertRule').mockResolvedValue(quietRule);
    openForm();
    fireEvent.change(screen.getByPlaceholderText('e.g. Critical Auth Failure Spike'), { target: { value: 'Quiet' } });
    chooseOption(screen.getByLabelText('Rule Type'), 'Quiet Source (No Logs for a While)');
    const minutes = screen.getByLabelText('No Logs For (minutes)');
    fireEvent.change(minutes, { target: { value: '4' } });
    expect(minutes).toHaveAttribute('aria-invalid', 'true');
    // The browser's own check on the field stops a click; the dialog checks again on submit
    fireEvent.submit(screen.getByRole('button', { name: 'Create Rule' }).closest('form')!);
    expect(await screen.findByText(/must be between 5 minutes and 7 days/)).toBeInTheDocument();
    fireEvent.change(minutes, { target: { value: '10081' } });
    expect(minutes).toHaveAttribute('aria-invalid', 'true');
    expect(createSpy).not.toHaveBeenCalled();
  });

  it('opens an existing rule with its window in minutes and its recovery choice', () => {
    openForm({ ...quietRule, window_seconds: 7200, notify_recovery: false });
    expect(screen.getByLabelText('No Logs For (minutes)')).toHaveValue(120);
    expect(screen.getByLabelText('Tell me when logs arrive again')).not.toBeChecked();
  });

  it('switching back to a threshold rule drops a window longer than a day', () => {
    openForm({ ...quietRule, window_seconds: 3 * 86400 });
    chooseOption(screen.getByLabelText('Rule Type'), 'Threshold (Sliding Window)');
    expect(screen.getByLabelText('Window Duration (seconds)')).toHaveValue(60);
  });
});

describe('SilenceSourcesPanel', () => {
  it('lists the sources with their last log and marks those already quiet', async () => {
    const run = vi.fn().mockResolvedValue({
      sources: [
        { name: 'nas', kind: 'alias', app: null, last_seen: new Date(Date.now() - 60_000).toISOString(), quiet: false },
        { name: 'old-printer', kind: 'alias', app: null, last_seen: null, quiet: true },
        { name: 'docker-vm', kind: 'docker', app: 'plex', last_seen: null, quiet: null },
      ],
    });
    render(<SilenceSourcesPanel request={{ filter_host: null, filter_app: null, window_seconds: 1800 }} run={run} />);
    fireEvent.click(screen.getByRole('button', { name: 'List sources' }));
    expect(await screen.findByTestId('silence-sources-summary')).toHaveTextContent(
      'Watches 3 sources; 2 will be watched only from their next log.'
    );
    const list = screen.getByRole('list', { name: 'Sources this rule watches' });
    const rows = within(list).getAllByRole('listitem').map((li) => li.textContent);
    expect(rows[0]).toMatch(/^nas \(alias\)/);
    expect(rows[1]).toContain('already quiet');
    expect(rows[2]).toMatch(/^docker-vm \/ plex \(Docker host\)no time yet/);
  });

  it('says when nothing matches', async () => {
    const run = vi.fn().mockResolvedValue({ sources: [] });
    render(<SilenceSourcesPanel request={{ filter_host: 'ghost', filter_app: null, window_seconds: 1800 }} run={run} />);
    fireEvent.click(screen.getByRole('button', { name: 'List sources' }));
    expect(await screen.findByTestId('silence-sources-summary')).toHaveTextContent('No host alias, Docker host or address matches.');
  });
});

describe('quiet-source rows in Incident History', () => {
  const quiet = makeAlertHistoryItem({
    id: 3, rule_id: 7, rule_name: 'NAS went quiet', trigger_count: 2, event: 'silence',
    incident_summary: 'No logs for 30 min or more from:\n- **nas**: last log 2026-12-02 10:00 UTC (42 min ago)',
    triggered_at: '2026-12-02T10:42:00+00:00',
  });
  const back = makeAlertHistoryItem({
    ...quiet, id: 4, trigger_count: 1, event: 'recovery', incident_summary: 'Logs are arriving again from:\n- **nas**',
  });

  it('shows their own type and counts sources', () => {
    render(
      <AlertHistoryTab
        historyItems={[back, quiet]} historyTotal={2} isMobile={false}
        onSelectHistoryItem={vi.fn()} onDeleteHistoryItem={vi.fn()} onClearAllHistory={vi.fn()}
      />
    );
    expect(screen.getByText('Quiet Source')).toBeInTheDocument();
    expect(screen.getByText('Logs Again')).toBeInTheDocument();
    expect(screen.getByText(/No logs for 30 min or more from: nas: last log/)).toBeInTheDocument();
  });

  it('the detail names what happened and offers no Console window around a log', () => {
    render(<IncidentHistoryDetail item={quiet} ruleWindowSeconds={1800} />);
    expect(screen.getByText('(2 sources)')).toBeInTheDocument();
    expect(screen.getByText('Sources Sending No Logs')).toBeInTheDocument();
    expect(screen.queryByText(/AI Incident Diagnosis/)).toBeNull();
    expect(screen.queryByRole('link', { name: /Console/i })).toBeNull();
  });
});

describe('formatSilenceWindow', () => {
  it.each([
    [300, '5 min'], [1800, '30 min'], [3600, '1 h'], [5400, '1 h 30 min'], [86400, '1 d'], [108000, '1 d 6 h'], [604800, '7 d'],
  ])('%i seconds is %s', (seconds, text) => {
    expect(formatSilenceWindow(seconds)).toBe(text);
  });
});

import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { SeverityRulesTab, severityChange } from '../components/alerts/tabs/SeverityRulesTab.tsx';
import * as severityApi from '../api/severityRules.ts';
import * as logsApi from '../api/logs.ts';
import { chooseOption } from './selectDropdownHelpers.ts';
import { makeLogFacetsResponse, makeSeverityRule } from './apiFixtures.ts';

const rules = [
  makeSeverityRule({
    id: 1, name: 'UPS self test', app_pattern: 'apcupsd', message_pattern: 'Self Test completed', new_severity: 6, changed_count: 14,
  }),
  makeSeverityRule({
    id: 2, name: 'Router plugins', source_pattern: 'flint2', app_pattern: 'collectd', sent_severity: 3, new_severity: 6, is_enabled: false,
  }),
];

/** Add a typed pattern to the dialog's app dropdown, as a user does. */
function addApp(value: string) {
  fireEvent.click(screen.getByRole('button', { name: /^Apps or Containers/ }));
  const search = screen.getByPlaceholderText('Search or add app...');
  fireEvent.change(search, { target: { value } });
  fireEvent.keyDown(search, { key: 'Enter' });
  fireEvent.click(screen.getByTestId('dropdown-backdrop'));
}

describe('SeverityRulesTab', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(severityApi, 'fetchSeverityRules').mockResolvedValue([...rules]);
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({ sources: [], apps: ['apcupsd', 'collectd'] }));
  });

  it('lists the rules with what each changes and its counter', async () => {
    render(<SeverityRulesTab />);
    expect(await screen.findByText('UPS self test')).toBeInTheDocument();
    const ups = screen.getByTestId('severity-rule-row-1');
    expect(within(ups).getByText('Any severity, stored as Info (6)')).toBeInTheDocument();
    expect(within(ups).getByText('14 changed')).toBeInTheDocument();
    expect(within(ups).getByText('Self Test completed')).toBeInTheDocument();
    const router = screen.getByTestId('severity-rule-row-2');
    expect(within(router).getByText('Sent as Error (3), stored as Info (6)')).toBeInTheDocument();
    expect(within(router).getByRole('button', { name: 'Disabled' })).toBeInTheDocument();
  });

  it('describes a rule with and without a sent severity', () => {
    expect(severityChange({ sent_severity: 1, new_severity: 6 })).toBe('Sent as Alert (1), stored as Info (6)');
    expect(severityChange({ sent_severity: null, new_severity: 4 })).toBe('Any severity, stored as Warning (4)');
  });

  it('shows an empty state with a create button', async () => {
    vi.spyOn(severityApi, 'fetchSeverityRules').mockResolvedValue([]);
    render(<SeverityRulesTab />);
    expect(await screen.findByText('No severity rules configured yet.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create Severity Rule' })).toBeInTheDocument();
  });

  it('turns a rule on and off', async () => {
    const update = vi.spyOn(severityApi, 'updateSeverityRule').mockResolvedValue({ ...rules[1], is_enabled: true });
    render(<SeverityRulesTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Disabled' }));
    await waitFor(() => expect(update).toHaveBeenCalledWith(2, { is_enabled: true }));
    expect(within(screen.getByTestId('severity-rule-row-2')).getByRole('button', { name: 'Active' })).toBeInTheDocument();
  });

  it('creates a rule for an app, a sent severity and a new one', async () => {
    const created = makeSeverityRule({ id: 3, name: 'collectd as Info', app_pattern: 'collectd', sent_severity: 3, new_severity: 6 });
    const create = vi.spyOn(severityApi, 'createSeverityRule').mockResolvedValue(created);
    render(<SeverityRulesTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'New Rule' }));

    const save = screen.getByRole('button', { name: 'Create Rule' });
    expect(save).toBeDisabled();
    addApp('collectd');
    chooseOption(screen.getByRole('button', { name: /^Only When Sent As/ }), 'Error (3)');
    chooseOption(screen.getByRole('button', { name: /^Store As/ }), 'Info (6)');
    expect(save).toBeEnabled();
    fireEvent.click(save);

    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: '', message_pattern: '*', is_regex: false, sent_severity: 3, new_severity: 6, is_enabled: true,
        source_pattern: undefined, app_pattern: 'collectd',
      })
    );
    expect(await screen.findByText('Severity rule created.')).toBeInTheDocument();
    expect(screen.getByTestId('severity-rule-row-3')).toBeInTheDocument();
  });

  it('will not save a rule whose sent and new severity are the same', async () => {
    render(<SeverityRulesTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'New Rule' }));
    addApp('collectd');
    chooseOption(screen.getByRole('button', { name: /^Only When Sent As/ }), 'Info (6)');
    expect(screen.getByRole('alert')).toHaveTextContent('the rule would change nothing');
    expect(screen.getByRole('button', { name: 'Create Rule' })).toBeDisabled();
  });

  it('edits a rule, clearing its sent severity', async () => {
    const update = vi.spyOn(severityApi, 'updateSeverityRule').mockResolvedValue({ ...rules[1], sent_severity: null });
    render(<SeverityRulesTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit rule 2' }));
    expect(screen.getByDisplayValue('Router plugins')).toBeInTheDocument();
    chooseOption(screen.getByRole('button', { name: /^Only When Sent As/ }), 'Any severity');
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith(2, expect.objectContaining({ sent_severity: null, source_pattern: 'flint2', app_pattern: 'collectd' }))
    );
  });

  it('deletes a rule after asking', async () => {
    const remove = vi.spyOn(severityApi, 'deleteSeverityRule').mockResolvedValue({ status: 'ok' });
    render(<SeverityRulesTab />);
    fireEvent.click(await screen.findByRole('button', { name: 'Delete rule 1' }));
    expect(screen.getByText('Delete the severity rule “UPS self test”?')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete Rule' }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(1));
    await waitFor(() => expect(screen.queryByTestId('severity-rule-row-1')).not.toBeInTheDocument());
  });

  it('reports the rules to the panel once loaded', async () => {
    const onRulesChange = vi.fn();
    render(<SeverityRulesTab onRulesChange={onRulesChange} />);
    await waitFor(() => expect(onRulesChange).toHaveBeenCalledWith(rules));
  });

  it('shows the total changed counter and resets all counters from the overflow menu', async () => {
    const fetchSpy = vi
      .spyOn(severityApi, 'fetchSeverityRules')
      .mockResolvedValueOnce([...rules])
      .mockResolvedValue(rules.map((r) => ({ ...r, changed_count: 0 })));
    const resetSpy = vi.spyOn(severityApi, 'resetAllSeverityRuleCounters').mockResolvedValue({ status: 'ok' });

    render(<SeverityRulesTab />);
    await screen.findByText('UPS self test');
    expect(screen.getAllByText('14 changed').length).toBeGreaterThanOrEqual(2);

    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    const resetItem = screen.getByRole('menuitem', { name: /^Reset all counters/ });
    expect(resetItem).toHaveTextContent('Clears 14 changed across 1 rule');
    fireEvent.click(resetItem);

    const dialog = await screen.findByTestId('reset-counters-dialog');
    expect(
      within(dialog).getByText(
        'Sets the counters of 1 severity rule back to 0, clearing 14 changed lines. Lines changed from now on count from 1. Stored lines keep their severity.'
      )
    ).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reset counters' }));

    await waitFor(() => expect(resetSpy).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(2));
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    expect(screen.getByRole('menuitem', { name: /^Reset all counters/ })).toBeDisabled();
  });
});

import { templateToDropRule } from '../api/patterns.ts';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { CreateDropRuleModal } from '../components/alerts/CreateDropRuleModal.tsx';
import { splitPatternList } from '../utils/patternList.ts';
import * as dropRulesApi from '../api/dropRules.ts';
import * as aliasesApi from '../api/aliases.ts';
import { DropRule } from '../types.ts';
import { optionLabels } from './selectDropdownHelpers.ts';
import { makeDropRule, makeHostAlias } from './apiFixtures.ts';
import { getByTooltip, helpText } from './tooltipQueries.ts';

const mockRule: DropRule = makeDropRule({
  id: 10,
  name: 'Drop Healthchecks',
  source_pattern: '10.0.0.*',
  app_pattern: 'nginx',
  message_pattern: 'GET /healthz',
  is_regex: false,
  is_enabled: true,
  severity_threshold: null,
  dropped_count: 5,
  created_at: '2026-09-18T10:00:00Z',
});

describe('CreateDropRuleModal Component', () => {
  const onClose = vi.fn();
  const onSuccess = vi.fn();

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });

  it('closes immediately without warning when X button is clicked with no unsaved changes', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={onSuccess}
        ruleToEdit={mockRule}
      />
    );

    const closeBtn = screen.getByRole('button', { name: 'Close dialog' });
    fireEvent.click(closeBtn);

    expect(screen.queryByText('Unsaved Changes')).toBeNull();
    expect(onClose).toHaveBeenCalled();
  });

  it('warns about unsaved changes when user edits rule name and clicks X button', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={onSuccess}
        ruleToEdit={mockRule}
      />
    );

    const nameInput = screen.getByDisplayValue('Drop Healthchecks');
    fireEvent.change(nameInput, { target: { value: 'Drop All Healthchecks' } });

    const closeBtn = screen.getByRole('button', { name: 'Close dialog' });
    fireEvent.click(closeBtn);

    expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    expect(
      screen.getByText('You have unsaved changes. Closing now will discard those edits.')
    ).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('keeps editing when "Keep Editing" is clicked in unsaved changes confirmation', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={onSuccess}
        ruleToEdit={mockRule}
      />
    );

    const nameInput = screen.getByDisplayValue('Drop Healthchecks');
    fireEvent.change(nameInput, { target: { value: 'Drop All Healthchecks' } });

    const closeBtn = screen.getByRole('button', { name: 'Close dialog' });
    fireEvent.click(closeBtn);

    expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();

    const keepEditingBtn = screen.getByRole('button', { name: 'Keep Editing' });
    fireEvent.click(keepEditingBtn);

    expect(screen.queryByText('Unsaved Changes')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue('Drop All Healthchecks')).toBeInTheDocument();
  });

  it('discards edits and closes when "Discard Changes" is clicked in unsaved changes confirmation', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={onSuccess}
        ruleToEdit={mockRule}
      />
    );

    const nameInput = screen.getByDisplayValue('Drop Healthchecks');
    fireEvent.change(nameInput, { target: { value: 'Drop All Healthchecks' } });

    const closeBtn = screen.getByRole('button', { name: 'Close dialog' });
    fireEvent.click(closeBtn);

    const discardBtn = screen.getByRole('button', { name: 'Discard Changes' });
    fireEvent.click(discardBtn);

    expect(screen.queryByText('Unsaved Changes')).toBeNull();
    expect(onClose).toHaveBeenCalled();
  });

  it('warns about unsaved changes when user clicks Cancel button with edits', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={onSuccess}
        ruleToEdit={mockRule}
      />
    );

    const nameInput = screen.getByDisplayValue('Drop Healthchecks');
    fireEvent.change(nameInput, { target: { value: 'Drop All Healthchecks' } });

    const cancelBtn = screen.getByRole('button', { name: 'Cancel' });
    fireEvent.click(cancelBtn);

    expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('links the drop rules guide to the Ingestion Drop Rules anchor', () => {
    render(<CreateDropRuleModal isOpen={true} onClose={onClose} onSuccess={onSuccess} ruleToEdit={null} />);
    const link = getByTooltip(document.body, 'Open Drop Rules Documentation');
    expect(link.getAttribute('href')).toMatch(/RULES_GUIDE\.md#ingestion-drop-rules$/);
  });
});

describe('CreateDropRuleModal severity range and whole-line hint', () => {
  const HINT = /remove numbers, times or IDs that change between lines/i;

  it('uses "less severe" wording and help text for the severity range', () => {
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} onSuccess={vi.fn()} ruleToEdit={null} />);
    expect(optionLabels(screen.getByLabelText('Severity Range (Optional)'))).toEqual([
      'Any severity',
      'Debug (7) only',
      'Info (6) and less severe',
      'Notice (5) and less severe',
      'Warning (4) and less severe',
      'Error (3) and less severe',
    ]);
    expect(helpText('Severity Range')).toBe(
      'Only logs at this level or less severe are dropped. More severe logs are always kept. Leave blank to match every level.'
    );
  });

  it('shows the hint when the pattern is the whole sample line and hides it once edited', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={null}
        initialMessage="DHCPACK(eth0) 10.0.0.5 aa:bb"
      />
    );
    expect(screen.getByText(HINT)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/e\.g\. DHCPACK, query/), {
      target: { value: 'DHCPACK' },
    });
    expect(screen.queryByText(HINT)).toBeNull();
  });

  it('fills the sample from its own value and keeps the hint for the prefilled pattern', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={null}
        initialMessage="DHCPACK(eth0) 10.0.0.5 aa:bb"
        initialSample="Nov 30 03:00:12 DHCPACK(eth0) 10.0.0.5 aa:bb"
      />
    );
    expect(screen.getByPlaceholderText(/e\.g\. DHCPACK, query/)).toHaveValue('DHCPACK(eth0) 10.0.0.5 aa:bb');
    expect(screen.getByDisplayValue('Nov 30 03:00:12 DHCPACK(eth0) 10.0.0.5 aa:bb')).toBeInTheDocument();
    expect(screen.getByText(HINT)).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(/e\.g\. DHCPACK, query/), { target: { value: 'DHCPACK' } });
    expect(screen.queryByText(HINT)).toBeNull();
  });

  it('does not show the hint without a pattern or when editing', () => {
    const { unmount } = render(
      <CreateDropRuleModal isOpen={true} onClose={vi.fn()} onSuccess={vi.fn()} ruleToEdit={null} />
    );
    expect(screen.queryByText(HINT)).toBeNull();
    unmount();
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} onSuccess={vi.fn()} ruleToEdit={mockRule} />);
    expect(screen.queryByText(HINT)).toBeNull();
  });
});

describe('CreateDropRuleModal message pattern length', () => {
  it('accepts a message pattern as long as the backend allows', () => {
    const longPattern = 'x'.repeat(1000);
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={{ ...mockRule, message_pattern: longPattern }}
      />
    );
    const input = screen.getByPlaceholderText(/DHCPACK/);
    expect(input).toHaveAttribute('maxLength', '1000');
    expect(input).toHaveValue(longPattern);
  });
});

describe('CreateDropRuleModal host and app lists', () => {
  const hostTrigger = () => screen.getByRole('button', { name: /^Hosts or IPs/ });
  const appTrigger = () => screen.getByRole('button', { name: /^Apps or Containers/ });

  const toggleOption = (option: string) => {
    const row = screen.getAllByRole('button', { name: option }).find((el) => el.hasAttribute('aria-pressed'));
    fireEvent.click(row!);
  };
  const typePattern = (placeholder: string, value: string) => {
    const search = screen.getByPlaceholderText(placeholder);
    fireEvent.change(search, { target: { value } });
    fireEvent.keyDown(search, { key: 'Enter' });
  };
  const closeDropdown = () => fireEvent.click(screen.getByTestId('dropdown-backdrop'));

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('creates a rule for several hosts and apps, from the lists and typed patterns', async () => {
    const createSpy = vi.spyOn(dropRulesApi, 'createDropRule').mockResolvedValue({ ...mockRule, id: 11 });
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        availableSources={['pve-node1', 'pve-node2', 'router']}
        availableApps={['sshd', 'cron', 'nginx']}
      />
    );
    fireEvent.change(screen.getByPlaceholderText(/CRON Chatter/), { target: { value: 'Session noise' } });

    fireEvent.click(hostTrigger());
    // The open list is inside the dialog, so screen readers and the dialog's Tab trap reach it
    expect(screen.getByRole('dialog')).toContainElement(screen.getByPlaceholderText('Search or add host...'));
    toggleOption('pve-node1');
    toggleOption('pve-node2');
    typePattern('Search or add host...', '192.168.1.*');
    closeDropdown();

    fireEvent.click(appTrigger());
    toggleOption('sshd');
    typePattern('Search or add app...', 'cron*');
    closeDropdown();

    // The trigger names the field and lists the selection
    expect(hostTrigger()).toHaveAccessibleName('Hosts or IPs (Optional) pve-node1, pve-node2, 192.168.1.*');
    expect(appTrigger()).toHaveAccessibleName('Apps or Containers (Optional) sshd, cron*');
    // The sample host and app take the first entry
    expect(screen.getByPlaceholderText('e.g. 192.168.1.50')).toHaveValue('pve-node1');
    expect(screen.getByPlaceholderText('e.g. dnsmasq')).toHaveValue('sshd');

    fireEvent.click(screen.getByRole('button', { name: 'Create Rule' }));
    const confirm = await screen.findByTestId('drop-every-log-confirm');
    expect(confirm).toHaveTextContent(
      'every log from the hosts pve-node1, pve-node2, 192.168.1.* and from the apps sshd, cron* is discarded'
    );
    fireEvent.click(within(confirm).getByRole('button', { name: 'Drop every matching log' }));
    await waitFor(() =>
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Session noise',
          source_pattern: 'pve-node1, pve-node2, 192.168.1.*',
          app_pattern: 'sshd, cron*',
        })
      )
    );
  });

  it('opens a single-pattern rule as one entry and saves it unchanged', async () => {
    const onClose = vi.fn();
    const updateSpy = vi.spyOn(dropRulesApi, 'updateDropRule').mockResolvedValue(mockRule);
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={vi.fn()}
        ruleToEdit={mockRule}
        availableSources={['router']}
        availableApps={['nginx', 'sshd']}
      />
    );
    expect(hostTrigger()).toHaveAccessibleName('Hosts or IPs (Optional) 10.0.0.*');
    expect(appTrigger()).toHaveAccessibleName('Apps or Containers (Optional) nginx');

    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
      expect(updateSpy).toHaveBeenCalledWith(10, expect.objectContaining({ source_pattern: '10.0.0.*', app_pattern: 'nginx' }))
    );
  });

  it('edits a rule with lists: removing one entry saves the rest, and closing asks first', async () => {
    const onClose = vi.fn();
    const updateSpy = vi.spyOn(dropRulesApi, 'updateDropRule').mockResolvedValue(mockRule);
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={onClose}
        onSuccess={vi.fn()}
        ruleToEdit={{ ...mockRule, source_pattern: 'web-01, web-02', app_pattern: 'nginx, php-fpm' }}
        availableSources={['web-01']}
        availableApps={['nginx']}
      />
    );
    expect(hostTrigger()).toHaveAccessibleName('Hosts or IPs (Optional) web-01, web-02');
    // Unchanged lists are not unsaved changes
    fireEvent.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(appTrigger());
    toggleOption('nginx');
    closeDropdown();
    fireEvent.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));

    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
      expect(updateSpy).toHaveBeenCalledWith(
        10,
        expect.objectContaining({ source_pattern: 'web-01, web-02', app_pattern: 'php-fpm' })
      )
    );
  });

  it('clears a list with the button beside the trigger, not inside it', async () => {
    const updateSpy = vi.spyOn(dropRulesApi, 'updateDropRule').mockResolvedValue(mockRule);
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={{ ...mockRule, source_pattern: 'web-01, web-02' }}
      />
    );
    const clearButtons = screen.getAllByRole('button', { name: 'Clear selection' });
    expect(clearButtons).toHaveLength(2);
    for (const button of clearButtons) {
      expect(button.closest('[role="button"]')).toBeNull();
    }
    fireEvent.click(clearButtons[0]);
    expect(hostTrigger()).toHaveAccessibleName('Hosts or IPs (Optional) Any host or IP');
    // Clearing does not open the dropdown
    expect(screen.queryByTestId('dropdown-backdrop')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
      expect(updateSpy).toHaveBeenCalledWith(10, expect.objectContaining({ source_pattern: null, app_pattern: 'nginx' }))
    );
  });

  it('starts from the one host and app of the log it was opened from', () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        initialSource="pve-node1"
        initialApp="pvedaemon"
        availableSources={['pve-node1']}
        availableApps={[]}
      />
    );
    expect(hostTrigger()).toHaveAccessibleName('Hosts or IPs (Optional) pve-node1');
    expect(appTrigger()).toHaveAccessibleName('Apps or Containers (Optional) pvedaemon');
    expect(screen.getByDisplayValue('Drop pvedaemon Chatter')).toBeInTheDocument();
  });

  it('refuses a list longer than the backend allows', () => {
    const apps = Array.from({ length: 12 }, (_, i) => `container-number-${String(i).padStart(2, '0')}`);
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={{ ...mockRule, app_pattern: apps.join(', ') }}
      />
    );
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.click(appTrigger());
    typePattern('Search or add app...', 'one-more-container-name');
    closeDropdown();
    expect(screen.getByRole('alert')).toHaveTextContent('The app list is longer than 255 characters');
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
  });
});

describe('splitPatternList', () => {
  it('trims, drops empty parts and repeats in another case', () => {
    expect(splitPatternList(' sshd ,CRON,, cron , ngin* ')).toEqual(['sshd', 'CRON', 'ngin*']);
    expect(splitPatternList(null)).toEqual([]);
    expect(splitPatternList(' , ')).toEqual([]);
  });
});

describe('CreateDropRuleModal host aliases', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([
      makeHostAlias({ ip: '172.22.2.25', alias: 'nas', created_at: '2026-11-05T10:00:00Z' }),
    ]);
  });

  it('shows which IP is which alias, for a rule written against the IP before the alias existed', async () => {
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={{ ...mockRule, source_pattern: '172.22.2.25' }}
        availableSources={['nas', 'router']}
      />
    );
    expect(await screen.findByTestId('host-ip-alias-note')).toHaveTextContent(
      '172.22.2.25 is the IP of nas, so this rule drops its logs either way.'
    );

    fireEvent.click(screen.getByRole('button', { name: /^Hosts or IPs/ }));
    const rows = screen.getAllByRole('button').filter((el) => el.hasAttribute('aria-pressed'));
    expect(rows.map((el) => [el.textContent, el.getAttribute('aria-pressed')])).toEqual([
      ['nas172.22.2.25', 'false'],
      ['router', 'false'],
      ['172.22.2.25alias nas', 'true'],
    ]);

    // Searching for the IP finds the alias too
    fireEvent.change(screen.getByPlaceholderText('Search or add host...'), { target: { value: '172.22' } });
    const found = screen.getAllByRole('button').filter((el) => el.hasAttribute('aria-pressed'));
    expect(found.map((el) => el.textContent)).toEqual(['nas172.22.2.25', '172.22.2.25alias nas']);
  });

  it('shows no note for a host without an alias, or when the aliases cannot be loaded', async () => {
    vi.spyOn(aliasesApi, 'fetchAliases').mockRejectedValue(new Error('offline'));
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        ruleToEdit={{ ...mockRule, source_pattern: '172.22.2.25' }}
        availableSources={['nas']}
      />
    );
    await waitFor(() => expect(aliasesApi.fetchAliases).toHaveBeenCalled());
    expect(screen.queryByTestId('host-ip-alias-note')).toBeNull();
  });
});

describe('Saving a drop rule with no message pattern', () => {
  it('asks first, and Cancel saves nothing', async () => {
    const createSpy = vi.spyOn(dropRulesApi, 'createDropRule');
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} initialSource="truenas" availableSources={[]} availableApps={[]} />);

    fireEvent.click(screen.getByRole('button', { name: 'Create Rule' }));
    const confirm = await screen.findByTestId('drop-every-log-confirm');
    expect(confirm).toHaveTextContent('every log from the host truenas is discarded');
    fireEvent.click(within(confirm).getByRole('button', { name: 'Cancel' }));

    await waitFor(() => expect(screen.queryByTestId('drop-every-log-confirm')).not.toBeInTheDocument());
    expect(createSpy).not.toHaveBeenCalled();
  });

  it('does not ask when the rule has a message pattern', async () => {
    const createSpy = vi.spyOn(dropRulesApi, 'createDropRule').mockResolvedValue(makeDropRule({}));
    render(
      <CreateDropRuleModal isOpen={true} onClose={vi.fn()} initialSource="truenas" initialMessage="smartd ok" availableSources={[]} availableApps={[]} />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Create Rule' }));
    await waitFor(() => expect(createSpy).toHaveBeenCalled());
    expect(screen.queryByTestId('drop-every-log-confirm')).not.toBeInTheDocument();
  });
});

describe('CreateDropRuleModal made from a log pattern', () => {
  const TEMPLATE = 'Poster for <*> [<**>] done';
  const REGEX = '^\\s*Poster\\s+for\\s+\\S+\\s*\\[[^\\]]+\\]\\s+done[^\\S\\n]*(?:\\n|$)';
  const SAMPLE = 'Poster for [481220][Who The Hell Is Hamish?] done';
  const patternRule = makeDropRule({ id: 20, name: 'Posters', app_pattern: 'sonarr', message_pattern: REGEX, is_regex: true, pattern_template: TEMPLATE });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  const messageBox = () => screen.getByPlaceholderText(/e\.g\. DHCPACK/) as HTMLInputElement;

  const renderFromPattern = () =>
    render(
      <CreateDropRuleModal
        isOpen={true}
        onClose={vi.fn()}
        initialApp="sonarr"
        initialMessage={REGEX}
        initialSample={SAMPLE}
        initialIsRegex={true}
        initialPatternTemplate={TEMPLATE}
      />
    );

  it('shows the log pattern instead of the expression, with the expression behind View regex', () => {
    renderFromPattern();
    const box = screen.getByTestId('log-pattern');
    expect(within(box).getByText('FROM PATTERNS')).toBeInTheDocument();
    expect(within(box).getByText('<**>')).toBeInTheDocument();
    expect(screen.queryByLabelText(/Interpret message pattern as Regular Expression/)).toBeNull();
    const view = within(box).getByRole('button', { name: 'View regex' });
    expect(view).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(view);
    expect(within(box).getByRole('button', { name: 'Hide regex' })).toHaveAttribute('aria-expanded', 'true');
    expect(box.querySelector('#log-pattern-regex')).toHaveTextContent(REGEX);
  });

  it('creates the rule with its log pattern, and keeps it after Edit expression with no change', async () => {
    const createSpy = vi.spyOn(dropRulesApi, 'createDropRule').mockResolvedValue({ ...patternRule, id: 21 });
    renderFromPattern();
    fireEvent.click(screen.getByRole('button', { name: 'Edit expression' }));
    expect(messageBox()).toHaveValue(REGEX);
    expect(screen.getByText('The rule keeps its log pattern.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Create Rule' }));
    await waitFor(() => expect(createSpy).toHaveBeenCalled());
    expect(createSpy.mock.calls[0][0]).toMatchObject({ message_pattern: REGEX, is_regex: true, pattern_template: TEMPLATE });
  });

  it('starts the sample from the log pattern when editing, which its own expression matches', () => {
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} ruleToEdit={patternRule} />);
    const sample = screen.getByPlaceholderText(/representative log line/) as HTMLTextAreaElement;
    expect(sample.value).toBe(TEMPLATE);
    expect(new RegExp(REGEX, 'i').test(sample.value)).toBe(true);
  });

  it('puts the log pattern in a JSON line when the rule was made from JSON lines, so its expression still matches', () => {
    const { pattern } = templateToDropRule(TEMPLATE, '{"level":"info","msg":"Poster for x [a b] done"}');
    const jsonRule = { ...patternRule, message_pattern: pattern };
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} ruleToEdit={jsonRule} />);
    const sample = screen.getByPlaceholderText(/representative log line/) as HTMLTextAreaElement;
    expect(sample.value).toBe(JSON.stringify({ msg: TEMPLATE }));
    expect(new RegExp(pattern, 'i').test(sample.value)).toBe(true);
  });

  it('moves focus to the expression on Edit expression, and back to Edit expression on Revert', () => {
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} ruleToEdit={patternRule} />);
    fireEvent.click(screen.getByRole('button', { name: 'Edit expression' }));
    expect(document.activeElement).toBe(messageBox());
    fireEvent.change(messageBox(), { target: { value: '^Poster for' } });
    fireEvent.click(screen.getByRole('button', { name: 'Revert to log pattern' }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Edit expression' }));
  });

  it('drops the log pattern when the expression is edited, and Revert to log pattern brings both back', async () => {
    const updateSpy = vi.spyOn(dropRulesApi, 'updateDropRule').mockResolvedValue(patternRule);
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} ruleToEdit={patternRule} />);
    fireEvent.click(screen.getByRole('button', { name: 'Edit expression' }));
    fireEvent.change(messageBox(), { target: { value: '^Poster for' } });
    expect(screen.getByText('Saving a new expression drops the log pattern.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Revert to log pattern' }));
    expect(screen.getByTestId('log-pattern')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Edit expression' }));
    fireEvent.click(screen.getByLabelText(/Interpret message pattern as Regular Expression/));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalled());
    expect(updateSpy.mock.calls[0][1]).toMatchObject({ is_regex: false, pattern_template: null });
  });

  it('drops the log pattern when a selection replaces the expression', async () => {
    const updateSpy = vi.spyOn(dropRulesApi, 'updateDropRule').mockResolvedValue(patternRule);
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} ruleToEdit={{ ...patternRule, message_pattern: REGEX }} />);
    const sample = screen.getByPlaceholderText('Paste a representative log line here...') as HTMLTextAreaElement;
    fireEvent.change(sample, { target: { value: SAMPLE } });
    sample.setSelectionRange(0, 10);
    fireEvent.select(sample);
    fireEvent.click(screen.getByRole('button', { name: 'Use selection as pattern' }));
    expect(screen.queryByTestId('log-pattern')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalled());
    expect(updateSpy.mock.calls[0][1].pattern_template).toBeNull();
    expect(updateSpy.mock.calls[0][1].message_pattern).not.toBe(REGEX);
  });

  it('a rule without a log pattern shows the expression box as before', () => {
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} ruleToEdit={mockRule} />);
    expect(screen.queryByTestId('log-pattern')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Revert to log pattern' })).toBeNull();
    expect(messageBox()).toHaveValue('GET /healthz');
  });
});

describe('CreateDropRuleModal severity pickers', () => {
  it('writes both severity pickers in the normal font at the text box size', () => {
    render(<CreateDropRuleModal isOpen={true} onClose={vi.fn()} onSuccess={vi.fn()} ruleToEdit={null} />);
    for (const label of ['Severity Range (Optional)', 'Sample Severity']) {
      const trigger = screen.getByLabelText(label);
      expect(trigger.className).not.toContain('font-mono');
      expect(trigger.className).toContain('px-3 py-2');
    }
  });
});

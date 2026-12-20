import { createRef } from 'react';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ArrowDownUp, Bell, FilterX } from 'lucide-react';
import { RuleCardHeader, RuleCardHeaderProps } from '../components/alerts/RuleCardHeader.tsx';

function mockViewport(mobile: boolean) {
  vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
    matches: mobile ? query.includes('max-width: 767px') : false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
}

function makeDropProps(overrides: Partial<RuleCardHeaderProps> = {}): RuleCardHeaderProps {
  return {
    title: 'Drop Rules',
    icon: <FilterX />,
    help: 'Drop noisy logs before storage.',
    counter: { total: 14_280, label: 'dropped' },
    refresh: { onRefresh: vi.fn(), isLoading: false },
    presets: {
      onOpen: vi.fn(),
      title: 'Browse and install pre-configured drop rule presets',
      menuSubtitle: 'Install pre-built drop rules',
    },
    onExportAll: vi.fn(),
    onFileImport: vi.fn(),
    fileInputRef: createRef<HTMLInputElement>(),
    resetCounters: {
      ruleNoun: 'drop rule',
      ruleCount: 3,
      total: 14_280,
      unit: ['dropped log', 'dropped logs'],
      subtitleUnit: ['dropped', 'dropped'],
      keeps: 'Logs dropped from now on count from 1.',
      onReset: vi.fn().mockResolvedValue(undefined),
    },
    onCreateNew: vi.fn(),
    createTitle: 'Create a new ingestion drop rule',
    ...overrides,
  };
}

describe('RuleCardHeader', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mockViewport(false);
  });

  it('shows counter pill, ghost Refresh, Presets, overflow trigger and New Rule on desktop (>= 768 px)', () => {
    const props = makeDropProps();
    render(<RuleCardHeader {...props} />);

    expect(screen.getByRole('heading', { name: 'Drop Rules' })).toBeInTheDocument();
    expect(screen.getByText('14,280 dropped')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Presets' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New Rule' })).toBeInTheDocument();

    const trigger = screen.getByRole('button', { name: 'More actions' });
    expect(trigger).toHaveAttribute('aria-haspopup', 'menu');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');

    const menu = screen.getByRole('menu', { name: 'Drop Rules actions' });
    const items = within(menu).getAllByRole('menuitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent('Export all rules');
    expect(items[1]).toHaveTextContent('Import rules (JSON)');
    expect(items[2]).toHaveTextContent('Reset all counters');
    expect(items[2]).toHaveTextContent('Clears 14,280 dropped across 3 rules');
    expect(within(menu).queryByRole('menuitem', { name: /^Browse Presets/ })).toBeNull();
    expect(within(menu).queryByRole('menuitem', { name: 'Refresh counts' })).toBeNull();
  });

  it('moves Presets and Refresh counts into the overflow menu on phones (< 768 px)', () => {
    mockViewport(true);
    const props = makeDropProps();
    render(<RuleCardHeader {...props} />);

    expect(screen.getByText('14,280 dropped')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Refresh' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Presets' })).toBeNull();
    expect(screen.getByRole('button', { name: 'New Rule' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    const menu = screen.getByRole('menu', { name: 'Drop Rules actions' });
    const items = within(menu).getAllByRole('menuitem');
    expect(items).toHaveLength(5);
    expect(items[0]).toHaveTextContent('Browse Presets');
    expect(items[0]).toHaveTextContent('Install pre-built drop rules');
    expect(items[1]).toHaveTextContent('Refresh counts');
    expect(items[2]).toHaveTextContent('Export all rules');
    expect(items[3]).toHaveTextContent('Import rules (JSON)');
    expect(items[4]).toHaveTextContent('Reset all counters');
    expect(items[4]).toHaveTextContent('Clears 14,280 dropped across 3 rules');
    expect(within(menu).getAllByRole('separator')).toHaveLength(2);
  });

  it('keeps Alert Rules without counter pill or Refresh and includes Presets in mobile overflow', () => {
    mockViewport(true);
    const onOpenPresets = vi.fn();
    render(
      <RuleCardHeader
        title="Alert Rules"
        icon={<Bell />}
        help="Checks new logs."
        presets={{
          onOpen: onOpenPresets,
          title: 'Browse presets',
          menuSubtitle: 'Install pre-built alert rules',
        }}
        onExportAll={vi.fn()}
        onFileImport={vi.fn()}
        fileInputRef={createRef<HTMLInputElement>()}
        resetCounters={{
          ruleNoun: 'alert rule',
          ruleCount: 1,
          total: 1,
          unit: ['firing', 'firings'],
          subtitleUnit: ['firing', 'firings'],
          keeps: 'History stays.',
          onReset: vi.fn().mockResolvedValue(undefined),
        }}
        onCreateNew={vi.fn()}
      />
    );

    expect(screen.getByRole('button', { name: 'New Rule' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    const menu = screen.getByRole('menu', { name: 'Alert Rules actions' });
    expect(within(menu).getByRole('menuitem', { name: /^Browse Presets/ })).toHaveTextContent(
      'Install pre-built alert rules'
    );
    expect(within(menu).queryByRole('menuitem', { name: 'Refresh counts' })).toBeNull();
    expect(within(menu).getByRole('menuitem', { name: /^Reset all counters/ })).toHaveTextContent(
      'Clears 1 firing across 1 rule'
    );

    fireEvent.click(within(menu).getByRole('menuitem', { name: /^Browse Presets/ }));
    expect(onOpenPresets).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('keeps Severity Rules without Presets, hides 0-counter pill, and shows disabled Reset all counters', () => {
    mockViewport(true);
    const onRefresh = vi.fn();
    render(
      <RuleCardHeader
        title="Severity Rules"
        icon={<ArrowDownUp />}
        help="Rewrites severities."
        counter={{ total: 0, label: 'changed' }}
        refresh={{ onRefresh, isLoading: false }}
        onExportAll={vi.fn()}
        onFileImport={vi.fn()}
        fileInputRef={createRef<HTMLInputElement>()}
        resetCounters={{
          ruleNoun: 'severity rule',
          ruleCount: 0,
          total: 0,
          unit: ['changed line', 'changed lines'],
          subtitleUnit: ['changed', 'changed'],
          keeps: 'Stored lines stay.',
          onReset: vi.fn().mockResolvedValue(undefined),
        }}
        onCreateNew={vi.fn()}
      />
    );

    expect(screen.queryByText(/changed$/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    const menu = screen.getByRole('menu', { name: 'Severity Rules actions' });
    expect(within(menu).queryByRole('menuitem', { name: /^Browse Presets/ })).toBeNull();
    expect(within(menu).getByRole('menuitem', { name: 'Refresh counts' })).toBeEnabled();
    const resetItem = within(menu).getByRole('menuitem', { name: /^Reset all counters/ });
    expect(resetItem).toBeDisabled();
    expect(resetItem).toHaveTextContent('Every counter is already 0');

    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Refresh counts' }));
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('triggers Import file input, Export all rules, and desktop Refresh and Presets', () => {
    const props = makeDropProps();
    const { container } = render(<RuleCardHeader {...props} />);
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const clickSpy = vi.spyOn(fileInput, 'click');

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(props.refresh?.onRefresh).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Presets' }));
    expect(props.presets?.onOpen).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Export all rules' }));
    expect(props.onExportAll).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Import rules (JSON)' }));
    expect(clickSpy).toHaveBeenCalledTimes(1);
  });

  it('supports keyboard navigation, skips disabled items, and returns focus on Escape, Tab and outside click', async () => {
    const props = makeDropProps({
      resetCounters: {
        ruleNoun: 'drop rule',
        ruleCount: 0,
        total: 0,
        unit: ['dropped log', 'dropped logs'],
        subtitleUnit: ['dropped', 'dropped'],
        keeps: 'Logs dropped from now on count from 1.',
        onReset: vi.fn().mockResolvedValue(undefined),
      },
    });
    render(<RuleCardHeader {...props} />);

    const trigger = screen.getByRole('button', { name: 'More actions' });
    act(() => {
      trigger.focus();
    });

    // ArrowDown opens the menu and focuses the first enabled item
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });
    const menu = await screen.findByRole('menu');
    const exportItem = within(menu).getByRole('menuitem', { name: 'Export all rules' });
    const importItem = within(menu).getByRole('menuitem', { name: 'Import rules (JSON)' });
    expect(document.activeElement).toBe(exportItem);

    // ArrowDown moves to Import, and next ArrowDown skips disabled Reset and wraps to Export
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(importItem);
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(exportItem);

    // ArrowUp wraps to last enabled item (Import), Home/End jump between enabled items
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(document.activeElement).toBe(importItem);
    fireEvent.keyDown(menu, { key: 'Home' });
    expect(document.activeElement).toBe(exportItem);
    fireEvent.keyDown(menu, { key: 'End' });
    expect(document.activeElement).toBe(importItem);

    // Escape closes and returns focus to the trigger
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger);

    // Tab closes and returns focus to the trigger
    fireEvent.click(trigger);
    const menu2 = await screen.findByRole('menu');
    fireEvent.keyDown(menu2, { key: 'Tab' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger);

    // Outside click closes and returns focus to the trigger
    fireEvent.click(trigger);
    await screen.findByRole('menu');
    fireEvent.click(screen.getByTestId('rule-actions-menu-backdrop'));
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('returns focus to the overflow trigger after closing the Reset Counters dialog', async () => {
    const props = makeDropProps();
    render(<RuleCardHeader {...props} />);
    const trigger = screen.getByRole('button', { name: 'More actions' });

    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole('menuitem', { name: /^Reset all counters/ }));
    const dialog = await screen.findByTestId('reset-counters-dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByTestId('reset-counters-dialog')).toBeNull());
    expect(document.activeElement).toBe(trigger);
  });

  it('focuses the last enabled menu item when opened with ArrowUp', async () => {
    const props = makeDropProps({
      resetCounters: {
        ruleNoun: 'drop rule',
        ruleCount: 0,
        total: 0,
        unit: ['dropped log', 'dropped logs'],
        subtitleUnit: ['dropped', 'dropped'],
        keeps: 'Logs dropped from now on count from 1.',
        onReset: vi.fn().mockResolvedValue(undefined),
      },
    });
    render(<RuleCardHeader {...props} />);
    const trigger = screen.getByRole('button', { name: 'More actions' });
    act(() => {
      trigger.focus();
    });

    fireEvent.keyDown(trigger, { key: 'ArrowUp' });
    const menu = await screen.findByRole('menu');
    expect(document.activeElement).toBe(within(menu).getByRole('menuitem', { name: 'Import rules (JSON)' }));
  });

  it('closes the menu and returns focus to the trigger when crossing the 768 px breakpoint', async () => {
    let matches = true;
    const listeners = new Set<(e: MediaQueryListEvent) => void>();
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      get matches() {
        return query.includes('max-width: 767px') ? matches : false;
      },
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: (_type: string, fn: EventListenerOrEventListenerObject) => {
        if (typeof fn === 'function') listeners.add(fn as (e: MediaQueryListEvent) => void);
      },
      removeEventListener: (_type: string, fn: EventListenerOrEventListenerObject) => {
        if (typeof fn === 'function') listeners.delete(fn as (e: MediaQueryListEvent) => void);
      },
      dispatchEvent: vi.fn(),
    }));

    const props = makeDropProps();
    render(<RuleCardHeader {...props} />);
    const trigger = screen.getByRole('button', { name: 'More actions' });
    fireEvent.click(trigger);
    const menu = await screen.findByRole('menu');
    expect(document.activeElement).toBe(within(menu).getByRole('menuitem', { name: /^Browse Presets/ }));

    act(() => {
      matches = false;
      listeners.forEach((fn) => fn({ matches: false } as MediaQueryListEvent));
    });

    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });
});

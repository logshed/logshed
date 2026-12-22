// Ticking rows, the keyboard cursor, the log drawer and the actions on selected logs.
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, type Mock } from 'vitest';
import { LiveLogStream } from '../components/logs/LiveLogStream.tsx';
import { buttonClass } from '../components/common/Button.tsx';
import { DESKTOP_LOG_ROW_HEIGHT, LOG_GRID_COLS_WITH_AI, LOG_GRID_COLS_WITHOUT_AI } from '../components/logs/LogRow.tsx';
import * as settingsApi from '../api/settings.ts';
import * as logsApi from '../api/logs.ts';
import * as aliasesApi from '../api/aliases.ts';
import * as dockerHostsApi from '../api/dockerHosts.ts';
import { LogEntry } from '../types.ts';
import { AliasContext } from '../context/AliasContext.tsx';
import * as notificationsApi from '../api/notifications.ts';
import * as alertsApi from '../api/alerts.ts';
import { DockerEndpoint } from '../types.ts';
import { MockEventSource, virtualizerControl, sampleLogs, renderWithContext, setupConsoleMocks, setupStreamMocks, setupConsoleControlsMocks } from './liveLogStreamSetup.tsx';
import { makeAlertRule, makeDockerEndpoint, makeHostAlias, makeLogContextResponse, makeLogFacetsResponse, makeLogListResult, makeSeverityRule, makeSystemSettings } from './apiFixtures.ts';
import * as severityRulesApi from '../api/severityRules.ts';
import { shownValue } from './selectDropdownHelpers.ts';
import { getAllByTooltip, queryAllByTooltip, tooltipOf } from './tooltipQueries.ts';
import { chooseCreateRule } from './createRuleMenu.ts';

vi.mock('@tanstack/react-virtual', async () => (await import('./liveLogStreamVirtualizer.ts')).virtualizerMock);

describe('Console selection and the log drawer', () => {
  setupConsoleMocks();

  it('handles checkbox clicking without bubbling to row detail modal', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    const logRows = document.querySelectorAll('.log-row');
    const firstRow = logRows[0];
    const checkboxContainer = firstRow.firstElementChild as HTMLElement;

    // Click checkbox container
    fireEvent.click(checkboxContainer);

    // Should select log without opening LogDetailModal
    await waitFor(() => {
      expect(screen.getByText('1 log selected')).toBeInTheDocument();
    });
    expect(screen.queryByText(/Log Record #101/i)).toBeNull();

    // Verify row maintains border-l-2 consistently without shifting
    expect(firstRow).toHaveClass('border-l-2', 'border-l-accent-500');
    expect(logRows[1]).toHaveClass('border-l-2', 'border-l-transparent');

    // Clicking anywhere else on row (e.g. message cell) opens detail modal
    const messageCell = screen.getByText('Nginx upstream connection timeout');
    fireEvent.click(messageCell);

    await waitFor(() => {
      expect(screen.getByText(/Log Record #101/i)).toBeInTheDocument();
    });

    // Test Newer/Older navigation in modal adhering to filtered stream (newest first)
    const prevBtn = screen.getByRole('button', { name: /Older log/i });
    const nextBtn = screen.getByRole('button', { name: /Newer log/i });
    expect(nextBtn).toBeDisabled(); // Row 0 is the newest log
    expect(prevBtn).toBeEnabled();

    // Click Older -> moves back in time to earlier log in row 1 (Log Record #102)
    fireEvent.click(prevBtn);
    await waitFor(() => {
      expect(screen.getByText(/Log Record #102/i)).toBeInTheDocument();
    });

    // Now Newer (forward in time) is enabled
    expect(nextBtn).toBeEnabled();
    fireEvent.click(nextBtn);
    await waitFor(() => {
      expect(screen.getByText(/Log Record #101/i)).toBeInTheDocument();
    });
  });

  it('keeps the log drawer open under the AI dialog it opens', async () => {
    const onDiagnoseAi = vi.fn();
    renderWithContext(<LiveLogStream onDiagnoseAi={onDiagnoseAi} />);
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());

    fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
    fireEvent.click(await screen.findByRole('button', { name: /Older log/i }));
    await waitFor(() => expect(screen.getByText(/Log Record #102/i)).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Explain with AI/i }));
    expect(onDiagnoseAi).toHaveBeenCalledTimes(1);
    expect(onDiagnoseAi.mock.calls[0][0].map((l: { id: number }) => l.id)).toEqual([102]);
    // Still open on log 102, so closing the AI dialog shows it again without a reopen
    expect(screen.getByText(/Log Record #102/i)).toBeInTheDocument();
    // Explaining a log ticks nothing, as the row's own Explain with AI icon does
    expect(screen.queryByText(/logs? selected/)).toBeNull();
  });

  it('leaves the ticked rows as they were when the drawer explains another log', async () => {
    const onDiagnoseAi = vi.fn();
    renderWithContext(<LiveLogStream onDiagnoseAi={onDiagnoseAi} />);
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());

    fireEvent.click(document.querySelectorAll('.log-row')[0].firstElementChild as HTMLElement); // tick log 101
    expect(screen.getByText('1 log selected')).toBeInTheDocument();
    fireEvent.click(document.querySelectorAll('.log-row')[1]); // open log 102 in the drawer
    await waitFor(() => expect(screen.getByText(/Log Record #102/i)).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Explain with AI/i }));
    expect(onDiagnoseAi.mock.calls[0][0].map((l: { id: number }) => l.id)).toEqual([102]);
    expect(screen.getByText('1 log selected')).toBeInTheDocument();
    const ticked = document.querySelectorAll('.log-row[aria-selected="true"]');
    expect(Array.from(ticked).map((r) => r.getAttribute('data-index'))).toEqual(['0']);
  });

  it('performs Shift-Click range selection across multiple hosts without error', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    const logRows = document.querySelectorAll('.log-row');
    const row0Checkbox = logRows[0].firstElementChild as HTMLElement; // id 101, host: homelab-host
    const row1Checkbox = logRows[1].firstElementChild as HTMLElement; // id 102, host: homelab-host

    // Click row 0 (index 0)
    fireEvent.click(row0Checkbox);
    expect(screen.getByText('1 log selected')).toBeInTheDocument();

    // Shift-click row 1 (index 1)
    fireEvent.click(row1Checkbox, { shiftKey: true });
    expect(screen.getByText('2 logs selected')).toBeInTheDocument();

    // Now shift-click row 3 (index 3) - row 2 is opnsense-router (cross-host selection)
    const row3Checkbox = logRows[3].firstElementChild as HTMLElement; // id 104, host: homelab-host
    fireEvent.click(row3Checkbox, { shiftKey: true });

    // Should select all 4 logs across both hosts without any errors
    await waitFor(() => {
      expect(screen.getByText('4 logs selected')).toBeInTheDocument();
      expect(screen.queryByText(/Range selection contained logs from multiple hosts/i)).toBeNull();
      expect(screen.getByText(/2 hosts/i)).toBeInTheDocument();
    });
  });

  it('deletes only the ticked logs still listed, as the dialog counts them', async () => {
    const deleteSpy = vi.spyOn(logsApi, 'deleteLogs').mockResolvedValue(undefined as any);
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
    const box = (row: number) => document.querySelectorAll('.log-row')[row].firstElementChild as HTMLElement;
    fireEvent.click(box(0)); // id 101
    fireEvent.click(box(1)); // id 102
    expect(screen.getByText('2 logs selected')).toBeInTheDocument();

    // The list loads again without log 101
    vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: sampleLogs.slice(1), total: 3 }));
    fireEvent.click(screen.getByLabelText('Search now'));
    await waitFor(() => expect(screen.getByText('1 log selected')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: 'Delete (1)' }));
    const dialog = await screen.findByRole('dialog', { name: 'Delete Selected Logs' });
    expect(dialog).toHaveTextContent('Permanently delete 1 selected log record?');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Delete' }));
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledTimes(1));
    expect(deleteSpy).toHaveBeenCalledWith({ log_ids: [102] });
  });

  it('gives a Shift-click range the new state of the row clicked, so it unticks as well as ticks', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });
    const box = (i: number) => document.querySelectorAll('.log-row')[i].firstElementChild as HTMLElement;
    const ticked = () =>
      Array.from(document.querySelectorAll('.log-row[aria-selected="true"]')).map((r) => r.getAttribute('data-index'));

    fireEvent.click(box(0));
    fireEvent.click(box(3), { shiftKey: true });
    expect(ticked()).toEqual(['0', '1', '2', '3']);
    // Untick a row in the middle, then Shift-click a ticked row: the range between them is unticked
    fireEvent.click(box(1));
    expect(ticked()).toEqual(['0', '2', '3']);
    fireEvent.click(box(3), { shiftKey: true });
    expect(ticked()).toEqual(['0']);
    // Shift-clicking an unticked row ticks the range from the last row clicked
    fireEvent.click(box(2), { shiftKey: true });
    expect(ticked()).toEqual(['0', '2', '3']);
  });

  it('supports individual multi-host selection and shows multi-host status in action bar', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    const logRows = document.querySelectorAll('.log-row');
    const row0Checkbox = logRows[0].firstElementChild as HTMLElement; // id 101, host: homelab-host
    const row2Checkbox = logRows[2].firstElementChild as HTMLElement; // id 103, host: opnsense-router

    // Select row 0 (homelab-host)
    fireEvent.click(row0Checkbox);
    expect(screen.getByText('1 log selected')).toBeInTheDocument();
    expect(screen.getAllByText('homelab-host').length).toBeGreaterThan(0);

    // Select row 2 (opnsense-router)
    fireEvent.click(row2Checkbox);
    expect(screen.getByText('2 logs selected')).toBeInTheDocument();
    expect(screen.getByText(/2 hosts/i)).toBeInTheDocument();
    expect(screen.queryByText(/Cannot select across different hosts/i)).toBeNull();
  });

  it('selects all logs currently in browser buffer with Select All action (capped at 200) and clears with Deselect All', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Locate "Select All" button in the toolbar
    const selectAllBtn = screen.getByRole('button', { name: /^Select All$/i });
    expect(selectAllBtn).toBeInTheDocument();

    // Click "Select All"
    fireEvent.click(selectAllBtn);

    // All 4 logs in sampleLogs are selected at once, from the list as rendered
    expect(screen.getByText('4 logs selected')).toBeInTheDocument();

    // Deselect All button should now be available in toolbar and floating action bar
    const deselectAllBtns = screen.getAllByRole('button', { name: /^Deselect All$/i });
    expect(deselectAllBtns.length).toBeGreaterThan(0);

    // Click Deselect All from the floating action bar or toolbar
    fireEvent.click(deselectAllBtns[0]);

    // Selection should be cleared
    await waitFor(() => {
      expect(screen.queryByText('4 logs selected')).toBeNull();
    });
  });

  it('toggles Select All and Deselect All via table header column checkbox', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Find table header toggle button (aria-label "Toggle select all in table")
    const headerToggle = screen.getByRole('button', { name: 'Toggle select all in table' });
    expect(headerToggle).toBeInTheDocument();

    // Click table header toggle to select all
    fireEvent.click(headerToggle);
    expect(screen.getByText('4 logs selected')).toBeInTheDocument();

    // Now button aria-label should be "Toggle deselect all in table"
    const headerDeselectToggle = screen.getByRole('button', { name: 'Toggle deselect all in table' });
    expect(headerDeselectToggle).toBeInTheDocument();

    // Click table header toggle to deselect all
    fireEvent.click(headerDeselectToggle);

    await waitFor(() => {
      expect(screen.queryByText('4 logs selected')).toBeNull();
    });
  });

  it('resets selectedLogIds when clearSelectionSignal is incremented', async () => {
    const { rerender } = renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} clearSelectionSignal={0} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Select all logs
    const selectAllBtn = screen.getByRole('button', { name: /^select all$/i });
    fireEvent.click(selectAllBtn);
    expect(screen.getByText('4 logs selected')).toBeInTheDocument();

    // Re-render with incremented clearSelectionSignal
    rerender(<LiveLogStream onDiagnoseAi={vi.fn()} clearSelectionSignal={1} />);

    await waitFor(() => {
      expect(screen.queryByText(/logs? selected/)).not.toBeInTheDocument();
    });
  });

  it('ticks every row when Select All is clicked the moment the rows first appear', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    // Outside act, React renders the first page as a browser does: its passive effects wait for a
    // later task, while a MutationObserver sees the rows at once. Click Select All right then.
    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const actEnvironment = g.IS_REACT_ACT_ENVIRONMENT;
    g.IS_REACT_ACT_ENVIRONMENT = false;
    try {
      await new Promise<void>((resolve) => {
        const observer = new MutationObserver(() => {
          if (!screen.queryByText('Nginx upstream connection timeout')) return;
          observer.disconnect();
          screen.getByRole('button', { name: /^Select All$/i }).click();
          resolve();
        });
        observer.observe(document.body, { childList: true, subtree: true, characterData: true });
      });
    } finally {
      g.IS_REACT_ACT_ENVIRONMENT = actEnvironment;
    }
    expect(screen.getByText('4 logs selected')).toBeInTheDocument();
  });

  it('keeps a drop rule name typed the moment the form appears', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
    fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
    await waitFor(() => expect(screen.getByText(/Log Record #101/i)).toBeInTheDocument());

    // The form is lazy loaded, so it renders outside act, as in a browser: type into it as soon as
    // it appears, before any passive effect has run
    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const actEnvironment = g.IS_REACT_ACT_ENVIRONMENT;
    g.IS_REACT_ACT_ENVIRONMENT = false;
    let nameInput: HTMLInputElement | null = null;
    let shownWith = '';
    try {
      await new Promise<void>((resolve) => {
        const observer = new MutationObserver(() => {
          nameInput = screen.queryByPlaceholderText(/e.g. CRON Chatter or Docker Healthchecks/i) as HTMLInputElement | null;
          if (!nameInput) return;
          observer.disconnect();
          shownWith = nameInput.value;
          fireEvent.change(nameInput, { target: { value: 'Custom Drop Rule Name' } });
          resolve();
        });
        observer.observe(document.body, { childList: true, subtree: true });
        chooseCreateRule('Drop Rule');
      });
    } finally {
      g.IS_REACT_ACT_ENVIRONMENT = actEnvironment;
    }
    // Let any pending effects run
    await act(async () => {});
    expect(shownWith).toBe('Drop nginx Chatter');
    expect(nameInput).toHaveValue('Custom Drop Rule Name');
  });

  it('preserves user modifications in Create Drop Rule modal when a new log arrives', async () => {
    renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
    });

    // Click log to open LogDetailModal
    const messageCell = screen.getByText('Nginx upstream connection timeout');
    fireEvent.click(messageCell);

    await waitFor(() => {
      expect(screen.getByText(/Log Record #101/i)).toBeInTheDocument();
    });

    // Click Create Drop Rule button
    chooseCreateRule('Drop Rule');

    // Drop rule modal opens
    await waitFor(() => {
      expect(screen.getByText('Create Ingestion Drop Rule')).toBeInTheDocument();
    });

    const ruleNameInput = screen.getByPlaceholderText(/e.g. CRON Chatter or Docker Healthchecks/i);
    fireEvent.change(ruleNameInput, { target: { value: 'Custom Drop Rule Name' } });
    expect(ruleNameInput).toHaveValue('Custom Drop Rule Name');

    // Also toggle regex checkbox
    const regexCheckbox = screen.getByRole('checkbox', { name: /Interpret message pattern as Regular Expression/i });
    fireEvent.click(regexCheckbox);
    expect(regexCheckbox).toBeChecked();

    // Now emit a new incoming SSE log
    const es = MockEventSource.instances[0];
    const newEntry: LogEntry = {
      id: 999,
      timestamp: '2026-09-03T14:45:00.000Z',
      received_at: '2026-09-03T14:45:00.010Z',
      source_ip: '192.168.1.50',
      source_alias: 'homelab-host',
      app_name: 'postfix',
      facility: 2,
      severity: 6,
      message: 'Incoming background mail log',
      raw: 'raw incoming mail log',
    };

    act(() => {
      es.emit('log', newEntry);
    });

    // Stream updates with the new log
    await waitFor(() => {
      expect(screen.getByText('Incoming background mail log')).toBeInTheDocument();
    });

    // The modal must still be open and user modifications must NOT be wiped
    expect(screen.getByText('Create Ingestion Drop Rule')).toBeInTheDocument();
    expect(ruleNameInput).toHaveValue('Custom Drop Rule Name');
    expect(regexCheckbox).toBeChecked();
  });

  describe('keyboard row cursor', () => {
    const loadList = async () => {
      renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
      await waitFor(() => {
        expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument();
      });
      const list = screen.getByRole('listbox', { name: 'Log list' });
      list.focus();
      return list;
    };
    const key = (el: HTMLElement, k: string, init: Record<string, unknown> = {}) => fireEvent.keyDown(el, { key: k, ...init });

    it('is one Tab stop whose arrow, page, Home and End keys move a cursor named by aria-activedescendant', async () => {
      virtualizerControl.scrollToIndex.mockClear();
      const list = await loadList();
      expect(list).toHaveAttribute('tabindex', '0');
      expect(list).toHaveAttribute('aria-multiselectable', 'true');
      expect(list).not.toHaveAttribute('aria-activedescendant');
      expect(within(list).getAllByRole('option')).toHaveLength(4);

      key(list, 'ArrowDown'); // the first key lands on the first row in view
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');
      key(list, 'ArrowDown');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-102');
      key(list, 'ArrowUp');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');
      key(list, 'ArrowUp'); // stays on the first row
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');
      key(list, 'End');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-104');
      expect(virtualizerControl.scrollToIndex).toHaveBeenLastCalledWith(3, { align: 'auto' });
      key(list, 'ArrowDown'); // stays on the last row
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-104');
      key(list, 'Home');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');
      // Four rows tall, so a page moves three rows (one stays in view for context)
      Object.defineProperty(list, 'clientHeight', { configurable: true, value: DESKTOP_LOG_ROW_HEIGHT * 4 });
      key(list, 'PageDown');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-104');
      key(list, 'PageUp');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');

      expect(document.getElementById('log-row-101')!.className).toContain('group-focus/loglist:ring-1');
      expect(document.getElementById('log-row-104')!.className).not.toContain('group-focus/loglist:ring-1');
    });

    it('pauses auto-scroll when the cursor moves, so new live rows do not carry the cursor row away', async () => {
      const list = await loadList();
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
      key(list, 'Enter'); // no cursor yet: nothing happens, and the stream keeps following
      expect(screen.getByText('Auto-Scroll ON')).toBeInTheDocument();
      key(list, 'ArrowDown');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');
      expect(screen.getByText('Paused')).toBeInTheDocument();
      key(list, 'ArrowDown');
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-102');
    });

    it('ticks the cursor row with Space and a range with Shift+Space', async () => {
      const list = await loadList();
      key(list, 'ArrowDown');
      key(list, ' ');
      expect(screen.getByText('1 log selected')).toBeInTheDocument();
      expect(document.getElementById('log-row-101')).toHaveAttribute('aria-selected', 'true');
      expect(document.getElementById('log-row-102')).toHaveAttribute('aria-selected', 'false');

      key(list, 'ArrowDown');
      key(list, 'ArrowDown');
      key(list, ' ', { shiftKey: true });
      expect(screen.getByText('3 logs selected')).toBeInTheDocument();

      key(list, ' '); // unticks the cursor row
      expect(screen.getByText('2 logs selected')).toBeInTheDocument();
      expect(document.getElementById('log-row-103')).toHaveAttribute('aria-selected', 'false');

      // Shift+Space on a ticked row unticks the range back to the last row ticked or unticked
      key(list, 'ArrowUp');
      key(list, ' ', { shiftKey: true });
      expect(screen.getByText('1 log selected')).toBeInTheDocument();
      expect(document.getElementById('log-row-101')).toHaveAttribute('aria-selected', 'true');
      expect(document.getElementById('log-row-102')).toHaveAttribute('aria-selected', 'false');
    });

    it('opens the cursor row with Enter, and Esc returns focus to the list with the cursor on the last log viewed', async () => {
      const list = await loadList();
      key(list, ' '); // nothing happens without a cursor
      key(list, 'Enter');
      expect(screen.queryByText('1 log selected')).toBeNull();
      expect(screen.queryByText(/Log Record #/i)).toBeNull();

      key(list, 'ArrowDown');
      key(list, 'Enter');
      await waitFor(() => {
        expect(screen.getByText(/Log Record #101/i)).toBeInTheDocument();
      });
      const drawer = screen.getByRole('dialog', { name: /Log Record #101/ });
      expect(drawer.contains(document.activeElement)).toBe(true);

      fireEvent.click(screen.getByRole('button', { name: /Older log/i }));
      await waitFor(() => {
        expect(screen.getByText(/Log Record #102/i)).toBeInTheDocument();
      });

      fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
      await waitFor(() => {
        expect(screen.queryByText(/Log Record #102/i)).toBeNull();
      });
      expect(list).toHaveFocus();
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-102');
    });

    it('outlines the cursor row only after a key moves the cursor, not after a mouse click', async () => {
      const list = await loadList();
      const ring = 'group-focus/loglist:ring-1';
      // Opening a row with the mouse puts the cursor on it, but draws no outline
      fireEvent.mouseDown(list);
      fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
      const drawer = await screen.findByRole('dialog', { name: /Log Record #101/ });
      fireEvent.keyDown(drawer, { key: 'Escape' });
      await waitFor(() => {
        expect(screen.queryByRole('dialog', { name: /Log Record #101/ })).toBeNull();
      });
      expect(list).toHaveAttribute('aria-activedescendant', 'log-row-101');
      expect(document.getElementById('log-row-101')!.className).not.toContain(ring);
      // Ticking rows with the mouse draws none either
      fireEvent.mouseDown(list);
      fireEvent.click(within(document.getElementById('log-row-102')!).getByTestId('log-row-checkbox'));
      expect(document.getElementById('log-row-101')!.className).not.toContain(ring);
      expect(document.getElementById('log-row-102')!.className).not.toContain(ring);

      key(list, 'ArrowDown');
      expect(document.getElementById('log-row-102')!.className).toContain(ring);
      fireEvent.mouseDown(list);
      expect(document.getElementById('log-row-102')!.className).not.toContain(ring);
    });

    it('rings the list for keyboard focus, but not after a mouse press followed by a lone Shift', async () => {
      // Chromium counts any key, Shift included, as keyboard use for :focus-visible, so a Shift held
      // for a Shift-click range after ticking a row would ring the whole list
      const list = await loadList();
      const ring = 'focus-visible:ring-1';
      expect(list.className).toContain(ring);
      fireEvent.mouseDown(list);
      fireEvent.click(within(document.getElementById('log-row-102')!).getByTestId('log-row-checkbox'));
      expect(list.className).not.toContain(ring);
      for (const modifier of ['Shift', 'Control', 'Alt', 'Meta']) key(list, modifier);
      expect(list.className).not.toContain(ring);
      // Any other key is keyboard use again
      key(list, 'ArrowDown');
      expect(list.className).toContain(ring);
      fireEvent.mouseDown(list);
      expect(list.className).not.toContain(ring);
      // Leaving the list ends the mouse press, so a later Tab back rings it
      fireEvent.blur(list);
      expect(list.className).toContain(ring);
    });

    it('leaves keys pressed with Ctrl, Meta or Alt alone', async () => {
      const list = await loadList();
      key(list, 'ArrowDown', { ctrlKey: true });
      key(list, 'End', { metaKey: true });
      key(list, 'ArrowDown', { altKey: true });
      expect(list).not.toHaveAttribute('aria-activedescendant');
    });

    it('is a plain region while there are no rows', async () => {
      (logsApi.fetchLogs as Mock).mockResolvedValue({ logs: [], total: 0, limit: 500, offset: 0 });
      renderWithContext(<LiveLogStream onDiagnoseAi={vi.fn()} />);
      const region = await screen.findByRole('region', { name: 'Log list' });
      expect(screen.queryByRole('listbox')).toBeNull();
      fireEvent.keyDown(region, { key: 'ArrowDown' });
      expect(region).not.toHaveAttribute('aria-activedescendant');
    });
  });
});

describe('Console drawer', () => {
  const { renderStream } = setupStreamMocks();

  it('does not render the log detail panel while it is closed', async () => {
    renderStream();
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());
    const es = MockEventSource.instances[MockEventSource.instances.length - 1];
    act(() => es.emit('log', { ...sampleLogs[0], id: 950, message: 'Fresh row' }));
    await waitFor(() => expect(screen.getByText('Fresh row')).toBeInTheDocument());
    expect(screen.queryByRole('dialog')).toBeNull();

    fireEvent.click(screen.getByText('Fresh row'));
    expect(await screen.findByText(/Log Record #950/i)).toBeInTheDocument();
  });

  it('keeps DownloadLogsDialog options (Mask secrets) across close and reopen', async () => {
    renderStream();
    await waitFor(() => expect(screen.getByText('Nginx upstream connection timeout')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Download/i }));
    const dialog = await screen.findByRole('dialog', { name: /Download Logs/i });
    const maskCheckbox = within(dialog).getByRole('checkbox', { name: /Mask secrets/i }) as HTMLInputElement;
    expect(maskCheckbox.checked).toBe(false);
    fireEvent.click(maskCheckbox);
    expect(maskCheckbox.checked).toBe(true);

    // Close and reopen: Mask secrets stays ticked
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog', { name: /Download Logs/i })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Download/i }));
    const reopened = await screen.findByRole('dialog', { name: /Download Logs/i });
    const maskCheckbox2 = within(reopened).getByRole('checkbox', { name: /Mask secrets/i }) as HTMLInputElement;
    expect(maskCheckbox2.checked).toBe(true);
  });
});

describe('Console selection, AI and drawer controls', () => {
  const { renderStream, mockSettings, waitForRows, setMobile } = setupConsoleControlsMocks();

  describe('AI controls', () => {
    it('hides row AI buttons, the actions column and "Run Analysis" when AI is off', async () => {
      mockSettings({ ai_enabled: false, has_ai_api_key: true });
      renderStream();
      await waitForRows();
      await act(async () => {});
      expect(queryAllByTooltip(document.body, 'Explain with AI')).toHaveLength(0);
      const header = screen.getByTestId('log-table-header');
      expect(within(header).queryByText('ACTIONS')).toBeNull();
      expect(header.className).toContain(LOG_GRID_COLS_WITHOUT_AI);
      expect(header.className).toContain('pl-0 pr-3');
      expect(header.className).not.toContain('_60px]');

      fireEvent.click(document.querySelectorAll('.log-row')[0].firstElementChild as HTMLElement);
      await screen.findByText('1 log selected');
      expect(screen.getByRole('button', { name: 'Delete (1)' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /Run Analysis/i })).toBeNull();
    });

    it('shows row AI buttons, the actions column and "Run Analysis" when AI is on', async () => {
      // AI on, with a key stored
      mockSettings({ ai_enabled: true, has_ai_api_key: true });
      const onDiagnoseAi = vi.fn();
      renderStream({ onDiagnoseAi });
      await waitForRows();
      await waitFor(() => expect(getAllByTooltip(document.body, 'Explain with AI').length).toBe(sampleLogs.length));
      const header = screen.getByTestId('log-table-header');
      expect(within(header).getByText('ACTIONS')).toBeInTheDocument();
      expect(header.className).toContain(LOG_GRID_COLS_WITH_AI);

      fireEvent.click(document.querySelectorAll('.log-row')[0].firstElementChild as HTMLElement);
      fireEvent.click(await screen.findByRole('button', { name: 'Run Analysis (1)' }));
      expect(onDiagnoseAi).toHaveBeenCalledWith([expect.objectContaining({ id: 101 })]);
      expect(screen.getByRole('button', { name: 'Delete (1)' })).toBeInTheDocument();
    });

    it('treats AI as off until settings have loaded', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockImplementation(() => new Promise(() => {}));
      renderStream();
      await waitForRows();
      expect(queryAllByTooltip(document.body, 'Explain with AI')).toHaveLength(0);
    });

    it('treats AI as off when settings fail to load', async () => {
      vi.spyOn(settingsApi, 'fetchSettings').mockRejectedValue(new Error('offline'));
      renderStream();
      await waitForRows();
      await act(async () => {});
      expect(queryAllByTooltip(document.body, 'Explain with AI')).toHaveLength(0);
    });

    it('hides the mobile card AI button when AI is off and shows it when AI is on', async () => {
      setMobile(true);
      mockSettings({ ai_enabled: false });
      const { unmount } = renderStream();
      await waitForRows();
      await act(async () => {});
      expect(queryAllByTooltip(document.body, 'Explain with AI')).toHaveLength(0);
      unmount();

      mockSettings({ ai_enabled: true });
      renderStream();
      await waitForRows();
      await waitFor(() => expect(getAllByTooltip(document.body, 'Explain with AI').length).toBe(sampleLogs.length));
    });

    it('passes the AI setting to the drawer: muted "Explain with AI" and no context AI action when off', async () => {
      mockSettings({ ai_enabled: false });
      const onDiagnoseAi = vi.fn();
      renderStream({ onDiagnoseAi });
      await waitForRows();
      await act(async () => {});
      fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
      const btn = await screen.findByRole('button', { name: /Explain with AI/i });
      expect(tooltipOf(btn)).toBe('AI features are turned off in Settings');
      // Still opens the AI modal, which explains how to turn AI on
      fireEvent.click(btn);
      expect(onDiagnoseAi).toHaveBeenCalledWith([expect.objectContaining({ id: 101 })]);
    });

    it('passes the AI setting to the drawer: primary "Explain with AI" when on', async () => {
      mockSettings({ ai_enabled: true });
      renderStream();
      await waitForRows();
      await waitFor(() => expect(getAllByTooltip(document.body, 'Explain with AI').length).toBeGreaterThan(0));
      fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
      await screen.findByText(/Log Record #101/i);
      // Row buttons are icon-only; the drawer's button is the one that shows the label
      const drawerBtns = screen
        .getAllByRole('button', { name: /^Explain with AI$/ })
        .filter((b) => b.textContent === 'Explain with AI');
      expect(drawerBtns).toHaveLength(1);
      expect(drawerBtns[0]).not.toHaveAttribute('title');
    });
  });

  describe('drawer Newer / Older', () => {
    it('steps to the row below with Older and the row above with Newer, by button and key', async () => {
      mockSettings({});
      renderStream();
      await waitForRows();
      fireEvent.click(screen.getByText('Postgres slow query detected'));
      await screen.findByText(/Log Record #102/i);

      fireEvent.click(screen.getByRole('button', { name: 'Older log' }));
      await screen.findByText(/Log Record #103/i);
      fireEvent.click(screen.getByRole('button', { name: 'Newer log' }));
      await screen.findByText(/Log Record #102/i);

      fireEvent.keyDown(document.body, { key: 'ArrowUp' });
      await screen.findByText(/Log Record #101/i);
      expect(screen.getByRole('button', { name: 'Newer log' })).toBeDisabled();
      fireEvent.keyDown(document.body, { key: 'k' });
      expect(screen.getByText(/Log Record #101/i)).toBeInTheDocument();

      fireEvent.keyDown(document.body, { key: 'j' });
      await screen.findByText(/Log Record #102/i);
      fireEvent.keyDown(document.body, { key: 'ArrowDown' });
      await screen.findByText(/Log Record #103/i);
      fireEvent.keyDown(document.body, { key: 'j' });
      await screen.findByText(/Log Record #104/i);
      expect(screen.getByRole('button', { name: 'Older log' })).toBeDisabled();
    });

    it('opens a Surrounding Context row outside the list and steps through that context back into the list', async () => {
      mockSettings({});
      const inList = sampleLogs.find((l) => l.id === 102)!;
      const outside: LogEntry = { ...inList, id: 900, timestamp: '2020-01-01T00:00:00Z', message: 'Context line not in the list' };
      // Oldest first, as the API returns it
      vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: 102, logs: [outside, inList] }));
      renderStream();
      await waitForRows();
      fireEvent.click(screen.getByText('Postgres slow query detected'));
      await screen.findByText(/Log Record #102/i);
      fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

      fireEvent.click(await screen.findByRole('button', { name: 'Open log #900' }));
      await screen.findByText(/Log Record #900/i);
      // Not in the Console's list: Newer and Older follow the context rows (newest first: 102, then 900)
      expect(screen.getByRole('button', { name: 'Older log' })).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Newer log' })).toBeEnabled();
      fireEvent.click(screen.getByRole('button', { name: 'Newer log' }));
      await screen.findByText(/Log Record #102/i);

      // Back in the list, Older steps through the Console's rows again
      fireEvent.click(screen.getByRole('button', { name: 'Older log' }));
      await screen.findByText(/Log Record #103/i);
    });

    it('names a context log opened outside the list with the current host alias, as the Console does', async () => {
      mockSettings({});
      vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([makeHostAlias({ ip: '10.9.9.9', alias: 'new-name' })]);
      const inList = sampleLogs.find((l) => l.id === 102)!;
      // Stored before the alias was added: the API returns the name it arrived with
      const outside: LogEntry = { ...inList, id: 900, timestamp: '2020-01-01T00:00:00Z', source_ip: '10.9.9.9', source_alias: 'old-name', host_self_reported: true, message: 'Context line not in the list' };
      vi.spyOn(logsApi, 'fetchLogContext').mockResolvedValue(makeLogContextResponse({ target_id: 102, logs: [outside, inList] }));
      renderStream();
      await waitForRows();
      fireEvent.click(screen.getByText('Postgres slow query detected'));
      await screen.findByText(/Log Record #102/i);
      fireEvent.click(screen.getByRole('button', { name: /Load Surrounding Context/i }));

      fireEvent.click(await screen.findByRole('button', { name: 'Open log #900' }));
      expect(await screen.findByRole('dialog', { name: 'Log Record #900 - new-name' })).toBeInTheDocument();
    });

    it('ignores the keys while typing in the search box', async () => {
      mockSettings({});
      renderStream();
      await waitForRows();
      fireEvent.click(screen.getByText('Postgres slow query detected'));
      await screen.findByText(/Log Record #102/i);
      const search = document.querySelector('input[type="text"], input:not([type])') as HTMLInputElement;
      expect(search).not.toBeNull();
      fireEvent.keyDown(search, { key: 'j' });
      fireEvent.keyDown(search, { key: 'ArrowUp' });
      expect(screen.getByText(/Log Record #102/i)).toBeInTheDocument();
    });
  });

  it('prefills Create Drop Rule with the host alias rather than the IP', async () => {
    mockSettings({});
    renderStream();
    await waitForRows();
    fireEvent.click(screen.getByText('Nginx upstream connection timeout'));
    await screen.findByRole('button', { name: /Create Rule from Log/i });
    chooseCreateRule('Drop Rule');
    // The dialog is loaded on first use
    const dialog = await screen.findByRole('dialog', { name: /Drop Rule/i });
    // The Host field shows the chosen host
    expect(await within(dialog).findByText('homelab-host')).toBeInTheDocument();
    expect(within(dialog).queryByText('192.168.1.50')).toBeNull();
  });

  it('switches Select All at the same 768px width as the mobile cards', async () => {
    mockSettings({});
    renderStream();
    await waitForRows();
    const group = screen.getByTestId('select-all-group');
    expect(group.className).toContain('hidden md:flex');
    expect(group.className).not.toContain('sm:flex');
    expect(within(group).getByRole('button', { name: 'Select All' })).toBeInTheDocument();
  });

  it('draws Select All and Deselect All as small buttons, as tall as Auto-Scroll beside them', async () => {
    mockSettings({});
    renderStream();
    await waitForRows();
    const group = screen.getByTestId('select-all-group');
    fireEvent.click(within(group).getByRole('button', { name: 'Select All' }));
    // Auto-Scroll is py-1 with 16 px of text, 26 px tall; the md size (py-1.5) made these 30 px
    for (const name of ['Select All', 'Deselect All']) {
      const button = within(group).getByRole('button', { name });
      expect(button.className).toContain(buttonClass('secondary', 'sm'));
      expect(button.className).not.toContain('py-1.5');
    }
  });
});

describe('Log drawer actions open dialogs over the drawer', () => {
  const bump = vi.fn();
  const renderStream = () =>
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: bump }}>
        <LiveLogStream onDiagnoseAi={vi.fn()} />
      </AliasContext.Provider>
    );
  const endpoint: DockerEndpoint = makeDockerEndpoint({
    id: 7,
    name: 'nas-docker',
    url: 'tcp://192.168.1.60:2375',
    source_alias: 'nas-docker',
    enabled: true,
    tls_enabled: false,
    exclude_containers: '',
    created_at: '2026-09-01T00:00:00Z',
    updated_at: '2026-09-01T00:00:00Z',
  });
  const dockerLog: LogEntry = {
    id: 201,
    timestamp: '2026-09-03T14:31:00.000Z',
    received_at: '2026-09-03T14:31:00.010Z',
    source_ip: '192.168.1.60',
    source_alias: 'nas-docker',
    app_name: 'jellyfin',
    facility: 1,
    severity: 6,
    message: 'Container log line',
    raw: 'Container log line',
    source_kind: 'docker',
  };
  const goneDockerLog: LogEntry = { ...dockerLog, id: 202, source_ip: '192.168.1.70', source_alias: 'old-docker', message: 'Old container line', raw: 'Old container line' };
  const unnamedLog: LogEntry = { ...sampleLogs[2], id: 203, source_ip: '10.0.0.9', source_alias: '10.0.0.9', message: 'Unnamed sender line', raw: '<14>Unnamed sender line' };
  const levelLog: LogEntry = { ...sampleLogs[0], id: 204, message: 'ERROR: Backup of VM 105 failed', raw: '<11>vzdump: ERROR: Backup of VM 105 failed' };

  beforeEach(() => {
    window.history.replaceState(null, '', '/');
    vi.restoreAllMocks();
    bump.mockClear();
    MockEventSource.instances = [];
    virtualizerControl.edgeRows = null;
    virtualizerControl.headOnly = false;
    vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: [...sampleLogs, dockerLog, goneDockerLog, unnamedLog, levelLog], total: 8, limit: 500, offset: 0 }));
    vi.spyOn(logsApi, 'fetchLogFacets').mockResolvedValue(makeLogFacetsResponse({ sources: ['homelab-host'], apps: ['nginx'], host_to_apps: {}, app_to_hosts: {} }));
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([]);
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([endpoint]);
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({}));
    vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockResolvedValue([]);
  });

  const openDrawer = async (message: string, record: number) => {
    renderStream();
    fireEvent.click(await screen.findByText(message));
    return screen.findByRole('dialog', { name: new RegExp(`Log Record #${record}`) });
  };

  it('Create Alert Rule opens the prefilled rule dialog on top, and the drawer is there after it', async () => {
    const drawer = await openDrawer('Nginx upstream connection timeout', 101);
    chooseCreateRule('Alert Rule', drawer);
    const dialog = await screen.findByRole('dialog', { name: 'Create New Alert Rule' });
    await waitFor(() => expect(within(dialog).getByPlaceholderText('e.g. Critical Auth Failure Spike')).toHaveValue('Alert on nginx'));
    expect(within(dialog).getByLabelText('From log')).toHaveValue('Nginx upstream connection timeout');
    expect(window.location.pathname).toBe('/');
    expect(screen.getByRole('dialog', { name: /Log Record #101/ })).toBeInTheDocument();

    const create = vi.spyOn(alertsApi, 'createAlertRule').mockResolvedValue(makeAlertRule({ id: 9 }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create Rule' }));
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith(expect.objectContaining({ name: 'Alert on nginx', filter_app: 'nginx', filter_host: 'homelab-host' }))
    );
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Create New Alert Rule' })).toBeNull());
    expect(screen.getByRole('dialog', { name: /Log Record #101/ })).toBeInTheDocument();
  });

  it('Create Alert Rule shows its form filled in, and keeps a name typed the moment it appears', async () => {
    const drawer = await openDrawer('Nginx upstream connection timeout', 101);
    // Opened outside act, as in a browser: type into the form as soon as it appears, before any
    // passive effect has run
    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const actEnvironment = g.IS_REACT_ACT_ENVIRONMENT;
    g.IS_REACT_ACT_ENVIRONMENT = false;
    let nameInput: HTMLInputElement | null = null;
    let shownWith = '';
    try {
      await new Promise<void>((resolve) => {
        const observer = new MutationObserver(() => {
          nameInput = screen.queryByPlaceholderText('e.g. Critical Auth Failure Spike') as HTMLInputElement | null;
          if (!nameInput) return;
          observer.disconnect();
          shownWith = nameInput.value;
          fireEvent.change(nameInput, { target: { value: 'My nginx alert' } });
          resolve();
        });
        observer.observe(document.body, { childList: true, subtree: true });
        chooseCreateRule('Alert Rule', drawer);
      });
    } finally {
      g.IS_REACT_ACT_ENVIRONMENT = actEnvironment;
    }
    // Let any pending effects run
    await act(async () => {});
    expect(shownWith).toBe('Alert on nginx');
    expect(nameInput).toHaveValue('My nginx alert');
  });

  it('Create Drop Rule opens on top of the drawer, which stays on the same log', async () => {
    const drawer = await openDrawer('Nginx upstream connection timeout', 101);
    chooseCreateRule('Drop Rule', drawer);
    const dialog = await screen.findByRole('dialog', { name: /Drop Rule/i });
    expect(screen.getByRole('dialog', { name: /Log Record #101/ })).toBeInTheDocument();
    // The form is filled in when it opens
    expect(within(dialog).getByDisplayValue('Drop nginx Chatter')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Drop Rule/i })).toBeNull());
    expect(screen.getByRole('dialog', { name: /Log Record #101/ })).toBeInTheDocument();
  });

  it('Create Drop Rule starts its pattern from the trimmed message and its sample from the stored one', async () => {
    const drawer = await openDrawer('Backup of VM 105 failed', 204);
    chooseCreateRule('Drop Rule', drawer);
    const dialog = await screen.findByRole('dialog', { name: /Drop Rule/i });
    // The pattern leaves out the leading level, so later lines with another time or level match too
    await waitFor(() => expect(within(dialog).getByDisplayValue('Backup of VM 105 failed')).toBeInTheDocument());
    // The tester checks the line the rule will really see
    expect(within(dialog).getByDisplayValue('ERROR: Backup of VM 105 failed')).toBeInTheDocument();
    // The whole-line tip still shows while the pattern is the prefilled text
    expect(within(dialog).getByTestId('whole-line-pattern-hint')).toBeInTheDocument();
  });

  it('Severity Rule opens a new rule filled in from the line, sent as its severity', async () => {
    const drawer = await openDrawer('Backup of VM 105 failed', 204);
    chooseCreateRule('Severity Rule', drawer);
    const dialog = await screen.findByRole('dialog', { name: 'Create Severity Rule' });
    expect(screen.getByRole('dialog', { name: /Log Record #204/ })).toBeInTheDocument();
    // The message as the drop rule takes it, without the leading level
    await waitFor(() => expect(within(dialog).getByPlaceholderText('e.g. Self Test completed')).toHaveValue('Backup of VM 105 failed'));
    expect(shownValue(within(dialog).getByRole('button', { name: /^Only When Sent As/ }))).toBe('Error (3)');
    expect(within(dialog).getByText('homelab-host')).toBeInTheDocument();
    expect(within(dialog).getByText('nginx')).toBeInTheDocument();
    // Opened unchanged: Cancel closes it without asking to discard
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Create Severity Rule' })).toBeNull());
    expect(screen.getByRole('dialog', { name: /Log Record #204/ })).toBeInTheDocument();
  });

  describe('a line a severity rule changed', () => {
    const rewritten: LogEntry = { ...sampleLogs[0], id: 205, severity: 6, sent_severity: 3, message: 'Backup job finished with warnings', raw: '<11>vzdump: Backup job finished with warnings' };
    const rule = makeSeverityRule({ id: 9, name: 'Quiet backups', app_pattern: 'nginx', sent_severity: 3, new_severity: 6 });
    beforeEach(() => {
      vi.spyOn(logsApi, 'fetchLogs').mockResolvedValue(makeLogListResult({ logs: [rewritten], total: 1, limit: 500, offset: 0 }));
      vi.spyOn(severityRulesApi, 'matchSeverityRule').mockResolvedValue({ rule_id: 9, rule_name: 'Quiet backups' });
    });

    it('offers Modify Severity Rule, which opens that rule to edit', async () => {
      vi.spyOn(severityRulesApi, 'fetchSeverityRules').mockResolvedValue([makeSeverityRule({ id: 3 }), rule]);
      const drawer = await openDrawer('Backup job finished with warnings', 205);
      fireEvent.click(within(drawer).getByRole('button', { name: /Create Rule from Log/i }));
      fireEvent.click(await within(drawer).findByRole('menuitem', { name: /^Modify Severity Rule/ }));
      const dialog = await screen.findByRole('dialog', { name: 'Edit Severity Rule' });
      expect(within(dialog).getByPlaceholderText('e.g. UPS self test is not an alert')).toHaveValue('Quiet backups');
    });

    it('opens a new rule from the line when that rule was deleted since', async () => {
      vi.spyOn(severityRulesApi, 'fetchSeverityRules').mockResolvedValue([]);
      const drawer = await openDrawer('Backup job finished with warnings', 205);
      fireEvent.click(within(drawer).getByRole('button', { name: /Create Rule from Log/i }));
      fireEvent.click(await within(drawer).findByRole('menuitem', { name: /^Modify Severity Rule/ }));
      const dialog = await screen.findByRole('dialog', { name: 'Create Severity Rule' });
      expect(shownValue(within(dialog).getByRole('button', { name: /^Only When Sent As/ }))).toBe('Error (3)');
    });
  });

  it('Add Host Alias opens the alias dialog with the address, saves, and reloads the names', async () => {
    const save = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(makeHostAlias({}));
    const drawer = await openDrawer('Unnamed sender line', 203);
    fireEvent.click(within(drawer).getByRole('button', { name: 'Add Host Alias' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add Host Alias' });
    expect(within(dialog).getByRole('textbox', { name: 'Address 1' })).toHaveValue('10.0.0.9');
    fireEvent.change(within(dialog).getByLabelText(/Friendly Host Alias/), { target: { value: 'printer' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Mapping' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({ id: null, alias: 'printer', notes: null, ips: ['10.0.0.9'], certificate_names: [] }));
    await waitFor(() => expect(bump).toHaveBeenCalled());
    expect(screen.queryByRole('dialog', { name: 'Add Host Alias' })).toBeNull();
    expect(screen.getByRole('dialog', { name: /Log Record #203/ })).toBeInTheDocument();
  });

  it('Modify Host Alias opens the alias dialog for editing, with its name', async () => {
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([makeHostAlias({ id: 7, ip: '192.168.1.1', alias: 'opnsense-router' })]);
    const drawer = await openDrawer('Default deny rule matched WAN block', 103);
    fireEvent.click(within(drawer).getByRole('button', { name: 'Modify Host Alias' }));
    const dialog = await screen.findByRole('dialog', { name: 'Edit Host Alias - opnsense-router' });
    expect(within(dialog).getByLabelText(/Friendly Host Alias/)).toHaveValue('opnsense-router');
    expect(within(dialog).getByRole('textbox', { name: 'Address 1' })).toHaveValue('192.168.1.1');
  });

  it('Modify Host Alias keeps the alias\'s notes and certificate names when it saves', async () => {
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([
      makeHostAlias({ id: 7, ip: '192.168.1.1', alias: 'opnsense-router', notes: 'rack 2', certificate_names: ['fw.example'] }),
    ]);
    const save = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(makeHostAlias({}));
    const drawer = await openDrawer('Default deny rule matched WAN block', 103);
    fireEvent.click(within(drawer).getByRole('button', { name: 'Modify Host Alias' }));
    const dialog = await screen.findByRole('dialog', { name: 'Edit Host Alias - opnsense-router' });
    expect(within(dialog).getByLabelText(/Notes/)).toHaveValue('rack 2');
    fireEvent.change(within(dialog).getByLabelText(/Friendly Host Alias/), { target: { value: 'router' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Update Mapping' }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({ id: 7, alias: 'router', notes: 'rack 2', ips: ['192.168.1.1'], certificate_names: ['fw.example'] }));
  });

  it('Modify Host Alias that cannot be read offers to add the address to the host of that name, keeping its notes', async () => {
    const fetchAliases = vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([makeHostAlias({ id: 7, ip: '192.168.1.1', alias: 'opnsense-router', notes: 'rack 2' })]);
    const save = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(makeHostAlias({}));
    const drawer = await openDrawer('Default deny rule matched WAN block', 103);
    fetchAliases.mockRejectedValue(new Error('offline'));
    fireEvent.click(within(drawer).getByRole('button', { name: 'Modify Host Alias' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add Host Alias' });
    expect(within(dialog).getByText('This alias could not be read: saving adds this address to the host alias with the name below.')).toBeInTheDocument();
    expect(within(dialog).getByLabelText(/Friendly Host Alias/)).toHaveValue('opnsense-router');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Mapping' }));
    // Without an id and with no notes, the server adds the address to that host and keeps its notes
    await waitFor(() => expect(save).toHaveBeenCalledWith({ id: null, alias: 'opnsense-router', notes: null, ips: ['192.168.1.1'], certificate_names: [] }));
  });

  it('Edit Docker Host opens the Docker host dialog for that host', async () => {
    const drawer = await openDrawer('Container log line', 201);
    fireEvent.click(await within(drawer).findByRole('button', { name: 'Edit Docker Host' }));
    const dialog = await screen.findByRole('dialog', { name: /Docker Host/ });
    expect(within(dialog).getByDisplayValue('tcp://192.168.1.60:2375')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: /Log Record #201/ })).toBeInTheDocument();
  });

  it('saving the Docker host dialog closes it and leaves the drawer', async () => {
    const update = vi.spyOn(dockerHostsApi, 'updateDockerEndpoint').mockResolvedValue({ ...endpoint });
    const drawer = await openDrawer('Container log line', 201);
    fireEvent.click(await within(drawer).findByRole('button', { name: 'Edit Docker Host' }));
    const dialog = await screen.findByRole('dialog', { name: /Docker Host/ });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Update Host' }));
    await waitFor(() => expect(update).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Edit Docker Host/ })).toBeNull());
    expect(bump).toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: /Log Record #201/ })).toBeInTheDocument();
  });

  it('a second press while the channels load opens one dialog, and none once the drawer has moved on', async () => {
    let release: (v: any[]) => void = () => {};
    const channels = vi.spyOn(notificationsApi, 'fetchNotificationChannels').mockImplementation(
      () => new Promise((r) => { release = r; })
    );
    const drawer = await openDrawer('Nginx upstream connection timeout', 101);
    chooseCreateRule('Alert Rule', drawer);
    chooseCreateRule('Alert Rule', drawer);
    expect(channels).toHaveBeenCalledTimes(1);
    await act(async () => release([]));
    expect(await screen.findAllByRole('dialog', { name: 'Create New Alert Rule' })).toHaveLength(1);
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Create New Alert Rule' })).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Create New Alert Rule' })).toBeNull());

    // Pressed, then the drawer steps to an older log before the channels arrive: no dialog
    chooseCreateRule('Alert Rule', screen.getByRole('dialog', { name: /Log Record #101/ }));
    fireEvent.click(within(screen.getByRole('dialog', { name: /Log Record #101/ })).getByRole('button', { name: /Older/ }));
    await screen.findByRole('dialog', { name: /Log Record #102/ });
    await act(async () => release([]));
    expect(screen.queryByRole('dialog', { name: 'Create New Alert Rule' })).toBeNull();
  });

  it('the drawer shows a new alias as soon as it is saved', async () => {
    vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(makeHostAlias({}));
    const aliases = vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([]);
    const ctx = { aliasVersion: 0, bumpAliasVersion: vi.fn() };
    const { rerender } = render(
      <AliasContext.Provider value={ctx}>
        <LiveLogStream onDiagnoseAi={vi.fn()} />
      </AliasContext.Provider>
    );
    fireEvent.click(await screen.findByText('Unnamed sender line'));
    const drawer = await screen.findByRole('dialog', { name: /Log Record #203/ });
    fireEvent.click(within(drawer).getByRole('button', { name: 'Add Host Alias' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add Host Alias' });
    fireEvent.change(within(dialog).getByLabelText(/Friendly Host Alias/), { target: { value: 'printer' } });
    aliases.mockResolvedValue([makeHostAlias({ ip: '10.0.0.9', alias: 'printer' })]);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Mapping' }));
    await waitFor(() => expect(ctx.bumpAliasVersion).toHaveBeenCalled());
    // The app bumps the shared version, and the Console reads the names again
    rerender(
      <AliasContext.Provider value={{ ...ctx, aliasVersion: 1 }}>
        <LiveLogStream onDiagnoseAi={vi.fn()} />
      </AliasContext.Provider>
    );
    expect(await screen.findByRole('dialog', { name: /Log Record #203 - printer/ })).toBeInTheDocument();
  });

  it('Configure Docker Host explains a deleted host, then re-adds it or adds a syslog alias, all over the drawer', async () => {
    const drawer = await openDrawer('Old container line', 202);
    fireEvent.click(within(drawer).getByRole('button', { name: 'Configure Docker Host' }));
    let notice = await screen.findByRole('dialog', { name: 'Docker Host Not Configured' });
    fireEvent.click(within(notice).getByRole('button', { name: 'Re-add Docker Host' }));
    const form = await screen.findByRole('dialog', { name: /Docker Host/ });
    expect(within(form).getByDisplayValue('tcp://192.168.1.70:2375')).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Docker Host Not Configured' })).toBeNull();
    expect(screen.getByRole('dialog', { name: /Log Record #202/ })).toBeInTheDocument();
    fireEvent.click(within(form).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /Docker Host/ })).toBeNull());

    fireEvent.click(within(drawer).getByRole('button', { name: 'Configure Docker Host' }));
    notice = await screen.findByRole('dialog', { name: 'Docker Host Not Configured' });
    fireEvent.click(within(notice).getByRole('button', { name: 'Add Syslog Host Alias' }));
    const alias = await screen.findByRole('dialog', { name: 'Add Host Alias' });
    expect(within(alias).getByRole('textbox', { name: 'Address 1' })).toHaveValue('192.168.1.70');
  });
});

// The demo's floating note: its links stay inside the app, and it can be closed and opened again.
import { createEvent, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DemoBanner } from '../demo/DemoBanner.tsx';
import { makeHistory } from '../demo/generator.ts';
import { alertRules } from '../demo/store.ts';
import { pathToAlertSubTab } from '../components/alerts/alertRoutes.ts';
import { parseFiltersFromUrl, parseViewModeFromUrl } from '../utils/filters.ts';
import { matchesSearchQuery } from '../utils/searchQuery.ts';

const BACKUP = 'Find out why the backup failed';
const RULES = 'Get told when it happens again';
const PATTERNS = 'See what makes the most noise';
const link = (name: string) => screen.getByRole('link', { name });
const openButton = () => screen.queryByRole('button', { name: 'Demo: try this' });

describe('demo note', () => {
  const onPopState = vi.fn();

  beforeEach(() => {
    window.history.replaceState(null, '', '/storage');
    onPopState.mockClear();
    window.addEventListener('popstate', onPopState);
  });

  afterEach(() => {
    window.removeEventListener('popstate', onPopState);
    window.history.replaceState(null, '', '/');
    vi.restoreAllMocks();
  });

  it('says the data is made up and links to the install guide', () => {
    render(<DemoBanner />);
    expect(screen.getByRole('note')).toHaveTextContent('are made up, nothing leaves your browser, and your changes reset when you reload');
    expect(link('Install LogShed')).toHaveAttribute('href', 'https://logshed.dev/#quickstart');
  });

  it('opens the failed backup in the Console, with the line that started it', () => {
    render(<DemoBanner />);
    fireEvent.click(link(BACKUP));
    expect(window.location.pathname).toBe('/');
    expect(onPopState).toHaveBeenCalledTimes(1);

    const { query } = parseFiltersFromUrl();
    const found = makeHistory(1).filter((log) => matchesSearchQuery(log, query!));
    expect(found.map((log) => log.message)).toEqual([
      expect.stringMatching(/^INFO: Starting Backup of VM 102/),
      expect.stringMatching(/^ERROR: Backup of VM 102 failed/),
    ]);
  });

  it('opens the alert rules, where a rule watches for failed backups', () => {
    render(<DemoBanner />);
    fireEvent.click(link(RULES));
    expect(pathToAlertSubTab(window.location.pathname)).toBe('rules');
    expect(alertRules.items.some((rule) => /backup/i.test(rule.name) && rule.is_enabled)).toBe(true);
  });

  it('opens the patterns view', () => {
    render(<DemoBanner />);
    fireEvent.click(link(PATTERNS));
    expect(window.location.pathname).toBe('/');
    expect(parseViewModeFromUrl()).toBe('patterns');
  });

  it('adds one history entry however often a link is followed, and works each time', () => {
    const push = vi.spyOn(window.history, 'pushState');
    render(<DemoBanner />);
    fireEvent.click(link(PATTERNS));
    fireEvent.click(link(PATTERNS));
    expect(push).toHaveBeenCalledTimes(1);
    expect(onPopState).toHaveBeenCalledTimes(2);
    fireEvent.click(link(BACKUP));
    expect(push).toHaveBeenCalledTimes(2);
  });

  it('leaves a click that opens a new tab to the browser', () => {
    render(<DemoBanner />);
    const click = createEvent.click(link(BACKUP), { ctrlKey: true });
    // Read before the listener below stops jsdom from following the link itself
    let handled = true;
    const stop = (e: Event) => { handled = e.defaultPrevented; e.preventDefault(); };
    window.addEventListener('click', stop, { once: true });
    fireEvent(link(BACKUP), click);
    expect(handled).toBe(false);
    expect(window.location.pathname).toBe('/storage');
  });

  it('closes to a button that opens it again, and keeps the keyboard focus', () => {
    render(<DemoBanner />);
    expect(document.body).toHaveFocus();
    fireEvent.click(screen.getByRole('button', { name: 'Hide the demo note' }));
    expect(screen.queryByRole('note')).toBeNull();
    expect(openButton()).toHaveFocus();
    fireEvent.click(openButton()!);
    expect(screen.getByRole('note')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Hide the demo note' })).toHaveFocus();
  });

  it('stays open on a wide screen after a link', () => {
    render(<DemoBanner />);
    fireEvent.click(link(BACKUP));
    expect(screen.getByRole('note')).toBeInTheDocument();
  });

  it('starts as the button on a phone, and goes back to it after a link', () => {
    const real = window.matchMedia;
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({ ...real(query), matches: query === '(max-width: 767px)' }));
    render(<DemoBanner />);
    expect(screen.queryByRole('note')).toBeNull();
    fireEvent.click(openButton()!);
    fireEvent.click(link(BACKUP));
    expect(screen.queryByRole('note')).toBeNull();
    expect(openButton()).toBeInTheDocument();
    expect(window.location.search).toContain('q=');
  });
});

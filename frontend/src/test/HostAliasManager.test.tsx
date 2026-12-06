import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { HostAliasManager } from '../components/aliases/HostAliasManager.tsx';
import * as aliasesApi from '../api/aliases.ts';
import { AliasContext, AliasContextValue } from '../context/AliasContext.tsx';
import { makeHostAlias } from './apiFixtures.ts';
import { getAllByTooltip } from './tooltipQueries.ts';

describe('HostAliasManager Component', () => {
  const mockAliases = [
    makeHostAlias({
      ip: '192.168.1.1',
      alias: 'router.local',
      notes: 'Main router',
      created_at: '2026-09-01T10:00:00Z',
    }),
    makeHostAlias({
      ip: '192.168.1.50',
      alias: 'proxmox-01',
      notes: null,
      created_at: '2026-09-02T11:00:00Z',
    }),
  ];

  const renderWithContext = (
    ui: React.ReactElement,
    contextValue: Partial<AliasContextValue> = {}
  ) => {
    const value: AliasContextValue = {
      aliasVersion: 0,
      bumpAliasVersion: vi.fn(),
      ...contextValue,
    };
    return {
      ...render(
        <AliasContext.Provider value={value}>
          {ui}
        </AliasContext.Provider>
      ),
      value,
    };
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue(mockAliases);
  });

  it('renders active host aliases in the table', async () => {
    renderWithContext(<HostAliasManager />);

    await waitFor(() => {
      expect(screen.getByText('Active Host Mappings (2)')).toBeInTheDocument();
    });

    expect(screen.getByText('192.168.1.1')).toBeInTheDocument();
    expect(screen.getByText('router.local')).toBeInTheDocument();
    expect(screen.getByText('Main router')).toBeInTheDocument();
    expect(screen.getByText('192.168.1.50')).toBeInTheDocument();
    expect(screen.getByText('proxmox-01')).toBeInTheDocument();
  });

  it('calls bumpAliasVersion when a host alias is saved', async () => {
    const bumpAliasVersion = vi.fn();
    const saveSpy = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(makeHostAlias({
      ip: '10.0.0.1',
      alias: 'gateway',
      notes: null,
      created_at: '2026-09-23T12:00:00Z',
    }));

    renderWithContext(<HostAliasManager />, { bumpAliasVersion });

    await waitFor(() => {
      expect(screen.getByText('Active Host Mappings (2)')).toBeInTheDocument();
    });

    const openAddBtn = screen.getByRole('button', { name: /Add Host Alias/i });
    fireEvent.click(openAddBtn);

    fireEvent.change(screen.getByPlaceholderText('e.g. 192.168.1.50'), {
      target: { value: '10.0.0.1' },
    });
    fireEvent.change(screen.getByPlaceholderText('e.g. Proxmox-Node-01'), {
      target: { value: 'gateway' },
    });

    const submitBtn = screen.getByRole('button', { name: /Add Mapping/i });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith({
        ip: '10.0.0.1',
        alias: 'gateway',
        notes: null,
      });
      expect(bumpAliasVersion).toHaveBeenCalledTimes(1);
    });
  });

  it('opens confirmation modal and disables confirm button while deletion is pending', async () => {
    let resolveDelete: (val: any) => void;
    const deletePromise = new Promise((resolve) => {
      resolveDelete = resolve;
    });
    const deleteSpy = vi.spyOn(aliasesApi, 'deleteAlias').mockImplementation(() => deletePromise as any);
    const bumpAliasVersion = vi.fn();

    renderWithContext(<HostAliasManager />, { bumpAliasVersion });

    await waitFor(() => {
      expect(screen.getByText('192.168.1.1')).toBeInTheDocument();
    });

    const deleteButtons = getAllByTooltip(document.body, 'Delete Alias');
    const firstDeleteBtn = deleteButtons[0];

    // Click trash button to trigger confirmation modal
    fireEvent.click(firstDeleteBtn);

    // Modal dialog should now be open
    let dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Delete Host Alias')).toBeInTheDocument();
    expect(within(dialog).getByText('Remove host alias mapping?')).toBeInTheDocument();

    // Verify Cancel button closes modal without deleting
    const cancelBtn = within(dialog).getByRole('button', { name: 'Cancel' });
    fireEvent.click(cancelBtn);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(deleteSpy).not.toHaveBeenCalled();
    expect(bumpAliasVersion).not.toHaveBeenCalled();

    // Reopen modal and confirm deletion
    fireEvent.click(firstDeleteBtn);
    dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Delete Host Alias')).toBeInTheDocument();

    const confirmDeleteBtn = within(dialog).getByRole('button', { name: /Delete Alias/i });
    expect(confirmDeleteBtn).not.toBeDisabled();

    // Click confirm delete in modal
    fireEvent.click(confirmDeleteBtn);

    // Button should now be disabled and show deleting state
    expect(confirmDeleteBtn).toBeDisabled();
    expect(within(dialog).getByText('Deleting...')).toBeInTheDocument();

    // Attempting second click should not trigger another deleteAlias call
    fireEvent.click(confirmDeleteBtn);
    expect(deleteSpy).toHaveBeenCalledTimes(1);
    expect(deleteSpy).toHaveBeenCalledWith('192.168.1.1');

    // Resolve deletion
    resolveDelete!({ status: 'deleted', ip: '192.168.1.1' });

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(bumpAliasVersion).toHaveBeenCalledTimes(1);
    });
  });

  it('renders mobile touch cards when viewport is under 768px', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      matches: query.includes('max-width: 767px'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    renderWithContext(<HostAliasManager />);

    await waitFor(() => {
      expect(screen.getByText('Active Host Mappings (2)')).toBeInTheDocument();
    });

    // In mobile view, the table header "SOURCE IP" is omitted
    expect(screen.queryByText('SOURCE IP')).not.toBeInTheDocument();

    // Mobile cards should render IP and alias
    expect(screen.getByText('192.168.1.1')).toBeInTheDocument();
    expect(screen.getByText('router.local')).toBeInTheDocument();
    expect(screen.getByText('Main router')).toBeInTheDocument();

    // Edit and Delete buttons should be present
    expect(getAllByTooltip(document.body, 'Edit Alias').length).toBe(2);
    expect(getAllByTooltip(document.body, 'Delete Alias').length).toBe(2);
  });
});

describe('HostAliasManager View logs action', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.history.pushState(null, '', '/settings/sources');
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([
      makeHostAlias({ ip: '192.168.1.1', alias: 'router.local', notes: 'Main router', created_at: '2026-09-01T10:00:00Z' }),
      makeHostAlias({ ip: '192.168.1.50', alias: 'proxmox 01', notes: null, created_at: '2026-09-02T11:00:00Z' }),
    ]);
  });

  const renderManager = () =>
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: vi.fn() }}>
        <HostAliasManager />
      </AliasContext.Provider>
    );

  it('opens the Console filtered to the alias', async () => {
    const popstate = vi.fn();
    window.addEventListener('popstate', popstate);
    renderManager();
    fireEvent.click(await screen.findByRole('button', { name: 'View logs for proxmox 01' }));

    expect(window.location.pathname).toBe('/');
    expect(new URLSearchParams(window.location.search).get('source')).toBe('proxmox 01');
    expect(popstate).toHaveBeenCalled();
    window.removeEventListener('popstate', popstate);
  });

  it('has a View logs button on every row and touch-sized edit and delete buttons', async () => {
    renderManager();
    await screen.findByText('router.local');
    expect(screen.getAllByRole('button', { name: /^View logs for / })).toHaveLength(2);
    for (const btn of getAllByTooltip(document.body, 'Edit Alias')) {
      expect(btn.className).toContain('max-md:min-w-8 max-md:min-h-8');
    }
    for (const btn of getAllByTooltip(document.body, 'Delete Alias')) {
      expect(btn.className).toContain('max-md:min-w-8 max-md:min-h-8');
    }
  });
});

describe('HostAliasManager long addresses', () => {
  const longIp = 'fd5e:7777:8888:9999:aaaa:bbbb:cccc:dddd';

  const mockMatchMedia = (mobile: boolean) =>
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      matches: mobile && query.includes('max-width: 767px'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([
      makeHostAlias({ ip: longIp, alias: 'core-switch', notes: null, created_at: '2026-12-06T10:00:00Z' }),
    ]);
  });

  it.each([
    ['phone', true],
    ['desktop', false],
  ])('cuts a full-length IPv6 address short on %s, with the whole address in its title', async (_name, mobile) => {
    mockMatchMedia(mobile);
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: vi.fn() }}>
        <HostAliasManager />
      </AliasContext.Provider>
    );

    const address = await screen.findByText(longIp);
    // The address gives way, so the row's actions stay inside the card
    expect(address).toHaveClass('truncate');
    expect(address).toHaveAttribute('title', longIp);
  });
});

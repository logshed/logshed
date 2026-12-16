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
        id: null,
        alias: 'gateway',
        notes: null,
        ips: ['10.0.0.1'],
        certificate_names: [],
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
    expect(deleteSpy).toHaveBeenCalledWith(mockAliases[0].id);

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

describe('HostAliasManager hosts with several addresses', () => {
  const dualStack = makeHostAlias({
    alias: 'nas',
    notes: 'Rack 2',
    created_at: '2026-09-01T10:00:00Z',
    addresses: [
      { ip: '192.168.1.20', created_at: '2026-09-01T10:00:00Z', last_seen: null },
      { ip: '2001:db8::20', created_at: '2026-09-02T10:00:00Z', last_seen: null },
    ],
  });

  const renderManager = () =>
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: vi.fn() }}>
        <HostAliasManager />
      </AliasContext.Provider>
    );

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([dualStack]);
    vi.spyOn(aliasesApi, 'fetchSelfReportedHosts').mockResolvedValue({ hosts: [], truncated: false, limit: 200 });
  });

  it('lists a host once, with each of its addresses', async () => {
    renderManager();

    const addresses = await screen.findByRole('list', { name: 'Addresses of nas' });
    expect(within(addresses).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['192.168.1.20', '2001:db8::20']);
    expect(screen.getByText('Active Host Mappings (1)')).toBeInTheDocument();
    expect(screen.getAllByText('nas')).toHaveLength(1);
  });

  it('edits the host with its addresses: one removed and one added are saved with its id', async () => {
    const saveSpy = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(dualStack);
    renderManager();
    await screen.findByRole('list', { name: 'Addresses of nas' });

    fireEvent.click(getAllByTooltip(document.body, 'Edit Alias')[0]);
    const dialog = screen.getByRole('dialog', { name: 'Edit Host Alias - nas' });
    expect(within(dialog).getByRole('textbox', { name: 'Address 1' })).toHaveValue('192.168.1.20');
    expect(within(dialog).getByRole('textbox', { name: 'Address 2' })).toHaveValue('2001:db8::20');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove address 192.168.1.20' }));
    // The box before the removed one takes focus; with none before, the next one
    expect(within(dialog).getByRole('textbox', { name: 'Address 1' })).toHaveFocus();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Address' }));
    const added = within(dialog).getByRole('textbox', { name: 'Address 2' });
    expect(added).toHaveFocus();
    fireEvent.change(added, { target: { value: ' fd00::20 ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Update Mapping' }));

    await waitFor(() =>
      expect(saveSpy).toHaveBeenCalledWith({
        id: dualStack.id, alias: 'nas', notes: 'Rack 2', ips: ['2001:db8::20', 'fd00::20'], certificate_names: [],
      })
    );
  });

  it('the last address cannot be removed, and the refusal of an address another host has is shown', async () => {
    vi.spyOn(aliasesApi, 'saveAlias').mockRejectedValue(
      new Error("192.168.1.30 already belongs to the host alias 'printer'. Remove it there first.")
    );
    renderManager();
    await screen.findByRole('list', { name: 'Addresses of nas' });

    fireEvent.click(screen.getByRole('button', { name: /Add Host Alias/i }));
    const dialog = screen.getByRole('dialog', { name: 'Add Host Alias' });
    expect(within(dialog).queryByRole('button', { name: /Remove address/ })).not.toBeInTheDocument();
    expect(within(dialog).getByText('If a host alias already has this name, these addresses are added to it.')).toBeInTheDocument();
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Address 1' }), { target: { value: '192.168.1.30' } });
    fireEvent.change(within(dialog).getByPlaceholderText('e.g. Proxmox-Node-01'), { target: { value: 'office' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Mapping' }));

    expect(await within(dialog).findByText(/already belongs to the host alias 'printer'/)).toBeInTheDocument();
  });

  it('the delete question names every address', async () => {
    renderManager();
    await screen.findByRole('list', { name: 'Addresses of nas' });

    fireEvent.click(getAllByTooltip(document.body, 'Delete Alias')[0]);

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('192.168.1.20, 2001:db8::20')).toBeInTheDocument();
    expect(within(dialog).getByText(/logs from these IP addresses/)).toBeInTheDocument();
  });
});

describe('HostAliasManager client certificate names', () => {
  const vps = makeHostAlias({
    alias: 'vps',
    notes: null,
    created_at: '2026-09-01T10:00:00Z',
    addresses: [{ ip: '203.0.113.7', created_at: '2026-09-01T10:00:00Z', last_seen: null }],
    certificate_names: ['vps.example'],
  });

  const renderManager = () =>
    render(
      <AliasContext.Provider value={{ aliasVersion: 0, bumpAliasVersion: vi.fn() }}>
        <HostAliasManager />
      </AliasContext.Provider>
    );

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([vps]);
    vi.spyOn(aliasesApi, 'fetchSelfReportedHosts').mockResolvedValue({ hosts: [], truncated: false, limit: 200 });
  });

  it('lists a host\'s certificate names after its addresses, and an edit saves them', async () => {
    const saveSpy = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(vps);
    renderManager();

    const addresses = await screen.findByRole('list', { name: 'Addresses of vps' });
    expect(within(addresses).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      '203.0.113.7', 'Client certificate vps.example',
    ]);

    fireEvent.click(getAllByTooltip(document.body, 'Edit Alias')[0]);
    const dialog = screen.getByRole('dialog', { name: 'Edit Host Alias - vps' });
    expect(within(dialog).getByRole('textbox', { name: 'Certificate name 1' })).toHaveValue('vps.example');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Certificate Name' }));
    const added = within(dialog).getByRole('textbox', { name: 'Certificate name 2' });
    expect(added).toHaveFocus();
    fireEvent.change(added, { target: { value: ' vps2.example ' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove certificate name vps.example' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Update Mapping' }));

    await waitFor(() =>
      expect(saveSpy).toHaveBeenCalledWith({
        id: vps.id, alias: 'vps', notes: null, ips: ['203.0.113.7'], certificate_names: ['vps2.example'],
      })
    );
  });

  it('each certificate name has its own Last seen beside its addresses\' ones', async () => {
    const seen = new Date(Date.now() - 5 * 60_000 - 10_000).toISOString();
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([
      { ...vps, certificates: [{ name: 'vps.example', last_seen: seen }], last_seen: seen },
    ]);
    renderManager();

    const times = await screen.findByRole('list', { name: 'Last seen, by address and certificate, for vps' });
    expect(within(times).getAllByRole('listitem').map((li) => li.textContent)).toEqual(['Not seen', '5 min ago']);
  });

  it('a host can be added with a certificate name and no address', async () => {
    const saveSpy = vi.spyOn(aliasesApi, 'saveAlias').mockResolvedValue(vps);
    renderManager();
    await screen.findByRole('list', { name: 'Addresses of vps' });

    fireEvent.click(screen.getByRole('button', { name: /Add Host Alias/i }));
    const dialog = screen.getByRole('dialog', { name: 'Add Host Alias' });
    // No certificate box until one is asked for
    expect(within(dialog).queryByRole('textbox', { name: /Certificate name/ })).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByPlaceholderText('e.g. Proxmox-Node-01'), { target: { value: 'router' } });
    const save = within(dialog).getByRole('button', { name: 'Add Mapping' });
    expect(save).toBeDisabled();
    expect(within(dialog).getByRole('textbox', { name: 'Address 1' })).toBeRequired();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Add Certificate Name' }));
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Certificate name 1' }), { target: { value: 'router.example' } });
    expect(within(dialog).getByRole('textbox', { name: 'Address 1' })).not.toBeRequired();
    expect(save).toBeEnabled();
    fireEvent.click(save);

    await waitFor(() =>
      expect(saveSpy).toHaveBeenCalledWith({ id: null, alias: 'router', notes: null, ips: [], certificate_names: ['router.example'] })
    );
  });

  it('the delete question names the certificate names', async () => {
    renderManager();
    await screen.findByRole('list', { name: 'Addresses of vps' });

    fireEvent.click(getAllByTooltip(document.body, 'Delete Alias')[0]);

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('vps.example')).toBeInTheDocument();
    expect(within(dialog).getByText(/logs from its addresses and client certificates/)).toBeInTheDocument();
  });

  it('the delete question for a host with certificate names only mentions no addresses', async () => {
    vi.spyOn(aliasesApi, 'fetchAliases').mockResolvedValue([{ ...vps, addresses: [] }]);
    renderManager();
    await screen.findByText('vps.example');

    fireEvent.click(getAllByTooltip(document.body, 'Delete Alias')[0]);

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Incoming logs from its client certificates will no longer be assigned a friendly alias.')).toBeInTheDocument();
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

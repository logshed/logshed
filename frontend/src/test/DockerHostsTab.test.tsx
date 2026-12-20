import { act, screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithQuery } from './queryClient.tsx';
import { afterEach, describe, it, expect, vi, beforeEach } from 'vitest';
import { DockerHostsTab } from '../components/settings/DockerHostsTab.tsx';
import * as dockerHostsApi from '../api/dockerHosts.ts';
import { DockerEndpoint } from '../types.ts';
import { makeDockerEndpoint, makeDockerEndpointTestResult } from './apiFixtures.ts';
import { getAllByTooltip, getByTooltip, helpText, tooltipOf } from './tooltipQueries.ts';

const mockEndpoints: DockerEndpoint[] = [
  makeDockerEndpoint({
    id: 1,
    name: 'Primary Docker',
    url: 'unix:///var/run/docker.sock',
    source_alias: 'docker',
    enabled: true,
    tls_enabled: false,
    ca_cert: null,
    client_cert: null,
    has_client_key: false,
    exclude_containers: 'gluetun',
    created_at: '2026-10-10T10:00:00Z',
    updated_at: '2026-10-10T10:00:00Z',
    is_connected: true,
    active_containers: 4,
    latency_ms: 1.5,
  }),
  makeDockerEndpoint({
    id: 2,
    name: 'Remote Worker',
    url: 'tcp://192.168.1.50:2375',
    source_alias: 'worker-1',
    enabled: true,
    tls_enabled: false,
    ca_cert: null,
    client_cert: null,
    has_client_key: false,
    exclude_containers: '',
    created_at: '2026-10-10T11:00:00Z',
    updated_at: '2026-10-10T11:00:00Z',
    is_connected: false,
    active_containers: 0,
    last_error: 'Connection refused',
  }),
];

describe('DockerHostsTab Component', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders empty state when no Docker endpoints exist', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);

    renderWithQuery(<DockerHostsTab />);

    await waitFor(() => {
      expect(screen.getByText('No Docker hosts configured')).toBeInTheDocument();
    });

    expect(screen.getByText('Docker Host Endpoints')).toBeInTheDocument();
    expect(screen.getByText('Configured Docker Hosts (0)')).toBeInTheDocument();
  });

  it('renders configured Docker endpoints with status and primary badge', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue(mockEndpoints);

    renderWithQuery(<DockerHostsTab />);

    await waitFor(() => {
      expect(screen.getByText('Configured Docker Hosts (2)')).toBeInTheDocument();
    });

    expect(screen.getByText('Primary Docker')).toBeInTheDocument();
    expect(screen.getByText('Remote Worker')).toBeInTheDocument();
    expect(screen.getByText('Primary')).toBeInTheDocument();
    expect(screen.getByText('Connected (4 active)')).toBeInTheDocument();
    expect(screen.getByText('Error')).toBeInTheDocument();
  });

  it('marks a TLS host whose certificate key may be forgeable, with the reason in its tooltip', async () => {
    const warning = 'CA certificate key is P-256, which may be forgeable: reissue it with RSA-3072 or P-384.';
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([
      mockEndpoints[0],
      { ...mockEndpoints[1], tls_enabled: true, key_warnings: [warning] },
    ]);

    renderWithQuery(<DockerHostsTab />);

    const badges = await screen.findAllByText('Weak key');
    expect(badges.length).toBeGreaterThan(0);
    for (const badge of badges) expect(tooltipOf(badge.closest('span'))).toBe(warning);
  });

  it('shows no weak key badge while TLS is off', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([
      { ...mockEndpoints[1], tls_enabled: false, key_warnings: ['CA certificate key is P-256, which may be forgeable: reissue it with RSA-3072 or P-384.'] },
    ]);

    renderWithQuery(<DockerHostsTab />);

    await screen.findAllByText('Remote Worker');
    expect(screen.queryByText('Weak key')).not.toBeInTheDocument();
  });

  it('lists weak certificate keys under the connection test result', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
    vi.spyOn(dockerHostsApi, 'testDockerEndpoint').mockResolvedValue(makeDockerEndpointTestResult({
      success: true,
      version: '27.3.1',
      latency_ms: 12.4,
      key_warnings: ['Client certificate key is Ed25519, which may be forgeable: reissue it with RSA-3072 or P-384.'],
    }));

    renderWithQuery(<DockerHostsTab />);
    await screen.findByText('No Docker hosts configured');
    fireEvent.click(screen.getByRole('button', { name: /Add Docker Host/i }));
    fireEvent.change(screen.getByLabelText(/^Docker Endpoint URL/i), { target: { value: 'tcp://192.168.1.50:2376' } });
    fireEvent.click(screen.getAllByRole('button', { name: /Test Connection/i })[0]);

    const note = await screen.findByRole('note');
    expect(note).toHaveTextContent('Client certificate key is Ed25519');
    expect(note).toHaveTextContent('LogShed does not refuse this key.');
    expect(screen.getByText(/Connection verified successfully/i)).toBeInTheDocument();
  });

  it('automatically derives source alias from host name when adding', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
    renderWithQuery(<DockerHostsTab />);

    await waitFor(() => {
      expect(screen.getByText('No Docker hosts configured')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Add Docker Host/i }));

    const nameInput = screen.getByLabelText(/Host Name/i);
    const aliasInput = screen.getByLabelText(/^Host Alias/i) as HTMLInputElement;

    fireEvent.change(nameInput, { target: { value: 'Unraid Server' } });
    expect(aliasInput.value).toBe('unraid-server');
  });

  it('opens add modal and creates a new endpoint', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue(mockEndpoints);
    const createSpy = vi.spyOn(dockerHostsApi, 'createDockerEndpoint').mockResolvedValue(makeDockerEndpoint({
      id: 3,
      name: 'Mini PC',
      url: 'tcp://192.168.1.60:2375',
      source_alias: 'minipc',
      enabled: true,
      tls_enabled: false,
      exclude_containers: '',
      created_at: '2026-10-11T12:00:00Z',
      updated_at: '2026-10-11T12:00:00Z',
    }));

    renderWithQuery(<DockerHostsTab />);

    await waitFor(() => {
      expect(screen.getByText('Configured Docker Hosts (2)')).toBeInTheDocument();
    });

    const addBtn = screen.getByRole('button', { name: /Add Docker Host/i });
    fireEvent.click(addBtn);

    expect(screen.getByRole('heading', { name: 'Add Docker Host' })).toBeInTheDocument();

    const nameInput = screen.getByLabelText(/Host Name/i);
    const urlInput = screen.getByLabelText(/^Docker Endpoint URL/i);
    const aliasInput = screen.getByLabelText(/^Host Alias/i);

    fireEvent.change(nameInput, { target: { value: 'Mini PC' } });
    fireEvent.change(urlInput, { target: { value: 'tcp://192.168.1.60:2375' } });
    fireEvent.change(aliasInput, { target: { value: 'minipc' } });

    const submitBtn = screen.getByRole('button', { name: 'Add Host' });
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Mini PC',
          url: 'tcp://192.168.1.60:2375',
          source_alias: 'minipc',
        })
      );
    });
  });

  it('tests connection from within add modal', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
    const testSpy = vi.spyOn(dockerHostsApi, 'testDockerEndpoint').mockResolvedValue(makeDockerEndpointTestResult({
      success: true,
      version: '27.3.1',
      latency_ms: 12.4,
    }));

    renderWithQuery(<DockerHostsTab />);

    await waitFor(() => {
      expect(screen.getByText('No Docker hosts configured')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Add Docker Host/i }));

    const urlInput = screen.getByLabelText(/^Docker Endpoint URL/i);
    fireEvent.change(urlInput, { target: { value: 'tcp://192.168.1.50:2375' } });

    const testBtn = screen.getAllByRole('button', { name: /Test Connection/i })[0];
    fireEvent.click(testBtn);

    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          url: 'tcp://192.168.1.50:2375',
        })
      );
      expect(screen.getByText(/Connection verified successfully/i)).toBeInTheDocument();
    });
  });

  it('deletes a secondary endpoint with confirmation', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue(mockEndpoints);
    const deleteSpy = vi.spyOn(dockerHostsApi, 'deleteDockerEndpoint').mockResolvedValue({
      status: 'ok',
    });

    renderWithQuery(<DockerHostsTab />);

    await waitFor(() => {
      expect(screen.getByText('Remote Worker')).toBeInTheDocument();
    });

    const deleteBtns = getAllByTooltip(document.body, 'Delete Host');
    expect(deleteBtns.length).toBe(1); // Only for host id 2

    fireEvent.click(deleteBtns[0]);

    expect(screen.getByRole('heading', { name: 'Remove Docker Host' })).toBeInTheDocument();
    expect(screen.getByText(/Are you sure you want to remove Docker host/i)).toBeInTheDocument();

    const confirmBtn = screen.getByRole('button', { name: 'Remove Host' });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(2);
    });
  });
});

const tlsEndpoint: DockerEndpoint = makeDockerEndpoint({
  id: 3,
  name: 'TLS Worker',
  url: 'tcp://192.168.1.70:2376',
  source_alias: 'tls-worker',
  enabled: true,
  tls_enabled: true,
  ca_cert: '-----BEGIN CERTIFICATE-----\nCA\n-----END CERTIFICATE-----',
  client_cert: '-----BEGIN CERTIFICATE-----\nCLIENT\n-----END CERTIFICATE-----',
  has_client_key: true,
  exclude_containers: '',
  created_at: '2026-10-10T12:00:00Z',
  updated_at: '2026-10-10T12:00:00Z',
  is_connected: true,
  active_containers: 1,
});

const openEditFor = async (hostName: string) => {
  await waitFor(() => {
    expect(screen.getByText(hostName)).toBeInTheDocument();
  });
  const row = screen.getByText(hostName).closest('tr') as HTMLElement;
  const editBtn = Array.from(row.querySelectorAll('button')).find(
    (b) => tooltipOf(b) === 'Edit Host'
  ) as HTMLButtonElement;
  fireEvent.click(editBtn);
  expect(screen.getByRole('heading', { name: 'Edit Docker Host' })).toBeInTheDocument();
};

describe('DockerHostsTab TLS credential handling', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('sends empty strings to clear stored certificates on update', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([tlsEndpoint]);
    const updateSpy = vi
      .spyOn(dockerHostsApi, 'updateDockerEndpoint')
      .mockResolvedValue({ ...tlsEndpoint, ca_cert: null, client_cert: null });

    renderWithQuery(<DockerHostsTab />);
    await openEditFor('TLS Worker');

    fireEvent.change(screen.getByLabelText('CA Certificate'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Client Certificate'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update Host' }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        3,
        expect.objectContaining({ ca_cert: '', client_cert: '' })
      );
    });
  });

  it('tells the backend not to use stored secrets when the stored key is marked for removal', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([tlsEndpoint]);
    const testSpy = vi.spyOn(dockerHostsApi, 'testDockerEndpoint').mockResolvedValue(makeDockerEndpointTestResult({
      success: false,
      error: 'TLS error',
    }));

    renderWithQuery(<DockerHostsTab />);
    await openEditFor('TLS Worker');

    fireEvent.click(screen.getByRole('button', { name: 'Remove stored key' }));
    fireEvent.click(screen.getAllByRole('button', { name: /Test Connection/i }).at(-1) as HTMLElement);

    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith(
        expect.objectContaining({ endpoint_id: 3, client_key: null, use_stored_secrets: false })
      );
    });
  });

  it('tells the backend not to use stored secrets when a stored certificate was cleared', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([tlsEndpoint]);
    const testSpy = vi.spyOn(dockerHostsApi, 'testDockerEndpoint').mockResolvedValue(makeDockerEndpointTestResult({
      success: false,
      error: 'TLS error',
    }));

    renderWithQuery(<DockerHostsTab />);
    await openEditFor('TLS Worker');

    fireEvent.change(screen.getByLabelText('Client Certificate'), { target: { value: '' } });
    fireEvent.click(screen.getAllByRole('button', { name: /Test Connection/i }).at(-1) as HTMLElement);

    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith(expect.objectContaining({ use_stored_secrets: false }));
    });
  });

  it('keeps using stored secrets when the TLS fields are unchanged', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([tlsEndpoint]);
    const testSpy = vi.spyOn(dockerHostsApi, 'testDockerEndpoint').mockResolvedValue(makeDockerEndpointTestResult({
      success: true,
      version: '27.3.1',
      latency_ms: 3,
    }));

    renderWithQuery(<DockerHostsTab />);
    await openEditFor('TLS Worker');

    fireEvent.click(screen.getAllByRole('button', { name: /Test Connection/i }).at(-1) as HTMLElement);

    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith(expect.objectContaining({ use_stored_secrets: true }));
    });
  });
});

describe('DockerHostsTab TLS host name verification', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('defaults to verifying the host name and sends the toggle on create and test', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([]);
    const testSpy = vi.spyOn(dockerHostsApi, 'testDockerEndpoint').mockResolvedValue(makeDockerEndpointTestResult({
      success: true,
      version: '27.3.1',
      latency_ms: 2,
    }));
    const createSpy = vi.spyOn(dockerHostsApi, 'createDockerEndpoint').mockResolvedValue({
      ...tlsEndpoint,
      id: 9,
      verify_hostname: false,
    });

    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => {
      expect(screen.getByText('No Docker hosts configured')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: /Add Docker Host/i }));
    fireEvent.change(screen.getByLabelText(/Host Name/i), { target: { value: 'By IP' } });
    fireEvent.change(screen.getByLabelText(/^Docker Endpoint URL/i), {
      target: { value: 'tcp://192.168.1.80:2376' },
    });
    fireEvent.click(screen.getByLabelText(/Use Mutual TLS/i));

    const toggle = screen.getByLabelText('Verify TLS host name') as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    expect(helpText('Verify TLS host name')).toBe(
      'Turn off only for daemons reached by IP whose certificate does not list that IP.'
    );

    fireEvent.click(screen.getAllByRole('button', { name: /Test Connection/i }).at(-1) as HTMLElement);
    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith(expect.objectContaining({ verify_hostname: true }));
    });

    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole('button', { name: 'Add Host' }));
    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(expect.objectContaining({ verify_hostname: false }));
    });
  });

  it('loads the stored setting when editing', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([
      { ...tlsEndpoint, verify_hostname: false },
    ]);
    const updateSpy = vi
      .spyOn(dockerHostsApi, 'updateDockerEndpoint')
      .mockResolvedValue({ ...tlsEndpoint, verify_hostname: false });

    renderWithQuery(<DockerHostsTab />);
    await openEditFor('TLS Worker');

    expect((screen.getByLabelText('Verify TLS host name') as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Update Host' }));
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(3, expect.objectContaining({ verify_hostname: false }));
    });
  });
});

describe('DockerHostsTab row enable toggle', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('ignores a second click while the toggle request is pending', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue(mockEndpoints);
    let resolveUpdate: (value: DockerEndpoint) => void = () => {};
    const updateSpy = vi.spyOn(dockerHostsApi, 'updateDockerEndpoint').mockImplementation(
      () =>
        new Promise<DockerEndpoint>((resolve) => {
          resolveUpdate = resolve;
        })
    );

    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => {
      expect(screen.getByText('Remote Worker')).toBeInTheDocument();
    });

    const row = screen.getByText('Remote Worker').closest('tr') as HTMLElement;
    const toggle = row.querySelector('button[aria-label="Disable host Remote Worker"]') as HTMLButtonElement;
    fireEvent.click(toggle);
    fireEvent.click(toggle);

    expect(updateSpy).toHaveBeenCalledTimes(1);
    expect(updateSpy).toHaveBeenCalledWith(2, { enabled: false });
    expect(toggle).toBeDisabled();

    resolveUpdate({ ...mockEndpoints[1], enabled: false });
    await waitFor(() => {
      expect(toggle).not.toBeDisabled();
    });
  });

  describe('after enabling a host', () => {
    const disabled = makeDockerEndpoint({
      id: 3, name: 'Media Box', url: 'tcp://10.0.0.30:2375', source_alias: 'media',
      enabled: false, is_connected: false, active_containers: 0, last_error: null,
    });
    const reconnecting = { ...disabled, enabled: true };
    const connected = { ...disabled, enabled: true, is_connected: true, active_containers: 2 };

    const flush = () => act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    const enableMediaBox = async () => {
      renderWithQuery(<DockerHostsTab />);
      await flush();
      fireEvent.click(screen.getByRole('button', { name: 'Enable host Media Box' }));
      await flush();
    };

    beforeEach(() => {
      vi.useFakeTimers({ shouldAdvanceTime: false });
      vi.spyOn(dockerHostsApi, 'updateDockerEndpoint').mockResolvedValue(reconnecting);
    });

    afterEach(() => {
      vi.useRealTimers();
    });

    it('loads the list again until the host connects, then stops the fast reloads', async () => {
      const fetchSpy = vi
        .spyOn(dockerHostsApi, 'fetchDockerEndpoints')
        .mockResolvedValueOnce([disabled])
        .mockResolvedValueOnce([reconnecting])
        .mockResolvedValue([connected]);
      await enableMediaBox();
      expect(screen.getByText('Reconnecting')).toBeInTheDocument();
      expect(fetchSpy).toHaveBeenCalledTimes(2);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3_000);
      });
      expect(screen.getByText('Connected (2 active)')).toBeInTheDocument();
      expect(fetchSpy).toHaveBeenCalledTimes(3);

      // Connected: back to the half-minute Last Seen pace, so no reloads in the next 25 s
      await act(async () => {
        await vi.advanceTimersByTimeAsync(25_000);
      });
      expect(fetchSpy).toHaveBeenCalledTimes(3);
    });

    it('stops the fast reloads after about a minute when the host never connects', async () => {
      const fetchSpy = vi
        .spyOn(dockerHostsApi, 'fetchDockerEndpoints')
        .mockResolvedValueOnce([disabled])
        .mockResolvedValue([reconnecting]);
      await enableMediaBox();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(63_000);
      });
      const afterMinute = fetchSpy.mock.calls.length;
      expect(afterMinute).toBeGreaterThanOrEqual(20);
      expect(afterMinute).toBeLessThanOrEqual(23);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      expect(fetchSpy.mock.calls.length - afterMinute).toBeLessThanOrEqual(1);
      expect(screen.getByText('Reconnecting')).toBeInTheDocument();
    });
  });
});

describe('DockerHostsTab row controls', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('uses a Power button whose label names the host and the action', async () => {
    const disabledHost = { ...mockEndpoints[1], enabled: false };
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([mockEndpoints[0], disabledHost]);
    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => expect(screen.getByText('Remote Worker')).toBeInTheDocument());

    const disable = screen.getByRole('button', { name: 'Disable host Primary Docker' });
    expect(tooltipOf(disable)).toBe('Disable host Primary Docker');
    const enable = screen.getByRole('button', { name: 'Enable host Remote Worker' });
    expect(tooltipOf(enable)).toBe('Enable host Remote Worker');
    // Disabled hosts are muted
    expect(enable.querySelector('svg')!.getAttribute('class')).toContain('text-fg-faint');
    expect(disable.querySelector('svg')!.getAttribute('class')).not.toContain('text-fg-faint');
  });

  it('shows a visible Test label on the row test button', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue(mockEndpoints);
    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => expect(screen.getByText('Remote Worker')).toBeInTheDocument());

    const row = screen.getByText('Remote Worker').closest('tr') as HTMLElement;
    const testBtn = getByTooltip(row, 'Test Connection') as HTMLButtonElement;
    expect(testBtn).toHaveTextContent('Test');
  });

  it('gives the icon actions the touch-target pattern with a gap between them', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue(mockEndpoints);
    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => expect(screen.getByText('Remote Worker')).toBeInTheDocument());

    const row = screen.getByText('Remote Worker').closest('tr') as HTMLElement;
    for (const title of ['Edit Host', 'Delete Host']) {
      const btn = getByTooltip(row, title) as HTMLButtonElement;
      expect(btn.className).toContain('max-md:min-w-8 max-md:min-h-8');
    }
    expect(getByTooltip(row, 'Edit Host').parentElement!.className).toContain('gap-1.5');
  });
});

describe('DockerHostsTab fields an environment variable sets on Primary Docker', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  const lockedPrimary = makeDockerEndpoint({
    ...mockEndpoints[0],
    url: 'tcp://socket-proxy:2375',
    exclude_containers: 'logshed',
    env_overrides: { url: 'DOCKER_HOST', enabled: 'ENABLE_DOCKER', exclude_containers: 'DOCKER_EXCLUDE_CONTAINERS' },
  });

  it('disables the row toggle with a badge naming the variable, and leaves other hosts alone', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([lockedPrimary, mockEndpoints[1]]);
    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => expect(screen.getByText('Remote Worker')).toBeInTheDocument());

    const toggle = screen.getByRole('button', { name: 'Disable host Primary Docker' });
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveAccessibleDescription('Locked by ENABLE_DOCKER');
    expect(screen.getByRole('button', { name: 'Disable host Remote Worker' })).toBeEnabled();
    expect(screen.getAllByTestId('env-lock')).toHaveLength(1);
  });

  it('shows a host DOCKER_HOST turns off as disabled and locked by DOCKER_HOST', async () => {
    const off = makeDockerEndpoint({
      ...mockEndpoints[0], url: 'none', enabled: false, is_connected: false,
      env_overrides: { url: 'DOCKER_HOST', enabled: 'DOCKER_HOST' },
    });
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([off]);
    renderWithQuery(<DockerHostsTab />);
    await waitFor(() => expect(screen.getByText('Disabled')).toBeInTheDocument());
    const toggle = screen.getByRole('button', { name: 'Enable host Primary Docker' });
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveAccessibleDescription('Locked by DOCKER_HOST');

    await openEditFor('Primary Docker');
    expect(screen.getByRole('button', { name: /Test Connection/ })).toBeDisabled();
    expect(screen.getByLabelText('Enable container collection')).toHaveAccessibleDescription('Locked by DOCKER_HOST');
  });

  it('disables the locked fields in the edit dialog and leaves them out of the save', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([lockedPrimary]);
    const updateSpy = vi.spyOn(dockerHostsApi, 'updateDockerEndpoint').mockResolvedValue(lockedPrimary);
    renderWithQuery(<DockerHostsTab />);
    await openEditFor('Primary Docker');

    const urlField = screen.getByRole('textbox', { name: /Docker Endpoint URL/ });
    expect(urlField).toBeDisabled();
    expect(urlField).toHaveValue('tcp://socket-proxy:2375');
    expect(urlField).toHaveAccessibleDescription(expect.stringContaining('Locked by DOCKER_HOST'));
    const exclude = screen.getByRole('textbox', { name: /Excluded Containers/ });
    expect(exclude).toBeDisabled();
    expect(exclude).toHaveAccessibleDescription(expect.stringContaining('Locked by DOCKER_EXCLUDE_CONTAINERS'));
    const enabled = screen.getByLabelText('Enable container collection');
    expect(enabled).toBeDisabled();
    expect(enabled).toHaveAccessibleDescription('Locked by ENABLE_DOCKER');
    expect(screen.getByRole('textbox', { name: /Host Alias/ })).toBeEnabled();

    fireEvent.change(screen.getByRole('textbox', { name: /Host Alias/ }), { target: { value: 'local-docker' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update Host' }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    const sent = updateSpy.mock.calls[0][1];
    expect(sent.source_alias).toBe('local-docker');
    expect(sent).not.toHaveProperty('url');
    expect(sent).not.toHaveProperty('enabled');
    expect(sent).not.toHaveProperty('exclude_containers');
  });

  it('sends every field for a host with nothing locked', async () => {
    vi.spyOn(dockerHostsApi, 'fetchDockerEndpoints').mockResolvedValue([mockEndpoints[0]]);
    const updateSpy = vi.spyOn(dockerHostsApi, 'updateDockerEndpoint').mockResolvedValue(mockEndpoints[0]);
    renderWithQuery(<DockerHostsTab />);
    await openEditFor('Primary Docker');
    expect(screen.queryByTestId('env-lock')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Update Host' }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][1]).toEqual(
      expect.objectContaining({ url: 'unix:///var/run/docker.sock', enabled: true, exclude_containers: 'gluetun' })
    );
  });
});

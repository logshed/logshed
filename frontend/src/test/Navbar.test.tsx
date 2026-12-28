import { render, screen, fireEvent, waitFor, cleanup, act, within } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import {
  Navbar,
  getMaintenanceBannerText,
  getNearLimitTooltip,
  LOOP_LAG_WARNING_MS,
  QUEUE_WARNING_DEPTH,
} from '../components/common/Navbar.tsx';
import * as systemApi from '../api/system.ts';
import { IngestionHealth, LOOP_LAG_HELP } from '../components/common/IngestionHealth.tsx';
import * as alertsApi from '../api/alerts.ts';
import { useNearLimit } from '../utils/nearLimit.ts';
import { makeMaintenanceSchedule, makeMaintenanceWindowResponse, makeVersionInfo } from './apiFixtures.ts';
import { getByTooltip, tooltipOf } from './tooltipQueries.ts';

vi.mock('../context/AuthContext.tsx', () => ({
  useAuth: () => ({
    logout: vi.fn(),
    isAuthenticated: true,
  }),
}));


const NearLimitProbe = () => <span data-testid="near-limit-probe">{useNearLimit() ?? 'none'}</span>;

describe('Navbar Component', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('navigates to console view when brand logo is clicked', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });

    const onTabChange = vi.fn();

    render(
      <Navbar
        activeTab="settings"
        onTabChange={onTabChange}
      />
    );

    await waitFor(() => {
      expect(systemApi.fetchHealth).toHaveBeenCalled();
    });

    const brandLogo = getByTooltip(document.body, 'Go to Console');
    // The logshed.dev wordmark: one word in white sans, not LOG plus a monospace SHED
    expect(brandLogo).toHaveTextContent(/^LogShed$/);
    expect(within(brandLogo).getByText('LogShed')).toHaveClass('font-bold', 'text-fg-strong', 'relative', 'top-px');
    expect(brandLogo.querySelector('.font-mono')).toBeNull();
    fireEvent.click(brandLogo);

    expect(onTabChange).toHaveBeenCalledWith('stream');
  });

  it('does not render LIVE / IDLE indicator and displays live rate when health is fetched', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 42,
      dropped_logs: 0,
      ingest_rate: 18.5,
    });

    const onTabChange = vi.fn();

    render(
      <Navbar
        activeTab="stream"
        onTabChange={onTabChange}
      />
    );

    // Ensure LIVE / IDLE indicator is absent
    expect(screen.queryByText('LIVE')).toBeNull();
    expect(screen.queryByText('IDLE')).toBeNull();

    // Verify rate, queue, and dropped displays
    await waitFor(() => {
      expect(screen.getByText('18.5 logs/s')).toBeInTheDocument();
      expect(screen.getByText('42')).toBeInTheDocument();
    });
  });

  it('supports Enter and Space keyboard activation on brand logo', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });

    const onTabChange = vi.fn();

    render(
      <Navbar
        activeTab="settings"
        onTabChange={onTabChange}
      />
    );

    await waitFor(() => {
      expect(systemApi.fetchHealth).toHaveBeenCalled();
    });

    const brandLogo = getByTooltip(document.body, 'Go to Console');
    expect(brandLogo).toHaveAttribute('role', 'button');
    expect(brandLogo).toHaveAttribute('tabIndex', '0');

    // Test Enter key
    fireEvent.keyDown(brandLogo, { key: 'Enter' });
    expect(onTabChange).toHaveBeenCalledWith('stream');

    // Test Space key
    onTabChange.mockClear();
    fireEvent.keyDown(brandLogo, { key: ' ' });
    expect(onTabChange).toHaveBeenCalledWith('stream');
  });

  it('shows Reset Console tooltip and calls onLogoClick on click, Enter, and Space while on Console', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({ status: 'ok' });
    const onTabChange = vi.fn();
    const onLogoClick = vi.fn();

    render(
      <Navbar
        activeTab="stream"
        onTabChange={onTabChange}
        onLogoClick={onLogoClick}
      />
    );

    await waitFor(() => {
      expect(systemApi.fetchHealth).toHaveBeenCalled();
    });

    const brandLogo = getByTooltip(document.body, 'Reset Console');
    fireEvent.click(brandLogo);
    fireEvent.keyDown(brandLogo, { key: 'Enter' });
    fireEvent.keyDown(brandLogo, { key: ' ' });

    expect(onLogoClick).toHaveBeenCalledTimes(3);
    expect(onTabChange).not.toHaveBeenCalled();
  });

  it('outlines the brand logo only for keyboard focus, not after a click', () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({ status: 'ok' });
    render(<Navbar activeTab="settings" onTabChange={vi.fn()} />);
    const brandLogo = getByTooltip(document.body, 'Go to Console');
    expect(brandLogo.className).toContain('focus-visible:ring-1');
    expect(brandLogo.className).not.toMatch(/(^|\s)focus:ring/);
  });

  it('renders all four navigation tabs and switches tabs on click', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });

    const onTabChange = vi.fn();

    render(
      <Navbar
        activeTab="stream"
        onTabChange={onTabChange}
      />
    );

    await waitFor(() => {
      expect(systemApi.fetchHealth).toHaveBeenCalled();
    });

    const consoleBtn = screen.getByRole('button', { name: /^Console$/i });
    const operationsBtn = screen.getByRole('button', { name: /^Operations$/i });
    const storageBtn = screen.getByRole('button', { name: /Storage/i });
    const settingsBtn = screen.getByRole('button', { name: /^Settings$/i });

    expect(consoleBtn).toBeInTheDocument();
    expect(operationsBtn).toBeInTheDocument();
    expect(operationsBtn).toHaveAccessibleName('Operations');
    expect(operationsBtn.querySelector('svg.lucide-activity')).toBeTruthy();
    expect(storageBtn).toBeInTheDocument();
    expect(settingsBtn).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Host Aliases/i })).toBeNull();

    fireEvent.click(operationsBtn);
    expect(onTabChange).toHaveBeenCalledWith('rules');

    fireEvent.click(storageBtn);
    expect(onTabChange).toHaveBeenCalledWith('storage');

    fireEvent.click(settingsBtn);
    expect(onTabChange).toHaveBeenCalledWith('settings');

    fireEvent.click(consoleBtn);
    expect(onTabChange).toHaveBeenCalledWith('stream');
  });

  it('displays subtle App update available notice next to Logout when newer version exists', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
      current_version: '1.1.0-beta.3',
      latest_version: '1.2.0',
      update_available: true,
      check_enabled: true,
      checked_at: 1700000000.0,
    }));

    render(
      <Navbar
        activeTab="stream"
        onTabChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('App update available')).toBeInTheDocument();
    });

    const updateLink = screen.getByRole('link', { name: /App update available/i });
    expect(updateLink).toHaveAttribute('href', 'https://github.com/logshed/logshed/releases/tag/v1.2.0');
    expect(updateLink).toHaveAttribute('target', '_blank');
  });

  it('keeps the update badge and the Rate figure on one line each on a phone', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
      current_version: '1.3.1',
      latest_version: '1.4.0',
      update_available: true,
      check_enabled: true,
      checked_at: 1700000000.0,
    }));

    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);

    // Named in full for screen readers and the tooltip, whatever the width
    const updateLink = await screen.findByRole('link', { name: 'App update available: v1.4.0' });
    expect(tooltipOf(updateLink)).toBe('App update available: v1.4.0');
    expect(updateLink.className).toContain('whitespace-nowrap');
    // Below sm only the icon and the version show (the icon alone below 360 px), with a tap target
    // stretched 10 px above and below the badge
    expect(within(updateLink).getByText('v1.4.0')).toHaveClass('sm:hidden', 'max-[359px]:hidden');
    expect(within(updateLink).getByText('App update available')).toHaveClass('hidden', 'sm:inline');
    expect(updateLink.className).toContain('max-sm:after:-inset-y-2.5');
    // The Rate figure never wraps to a second line
    expect(screen.getByText('0.0 logs/s').closest('button')!.className).toContain('whitespace-nowrap');
  });

  it('does not display App update available notice when check_enabled is false', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
      current_version: '1.1.0-beta.3',
      latest_version: '1.2.0',
      update_available: true,
      check_enabled: false,
      checked_at: 1700000000.0,
    }));

    render(
      <Navbar
        activeTab="stream"
        onTabChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(systemApi.fetchHealth).toHaveBeenCalled();
    });

    expect(screen.queryByText('App update available')).not.toBeInTheDocument();
  });

  it('renders repository migration notice banner when repo_deprecated is true', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue({
      current_version: '1.2.0',
      latest_version: '1.2.0',
      update_available: false,
      check_enabled: true,
      checked_at: 1700000000.0,
      repo_deprecated: true,
    });

    render(
      <Navbar
        activeTab="stream"
        onTabChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Repository Moved:')).toBeInTheDocument();
    });

    expect(screen.getByText(/ghcr\.io\/benhornertech\/logshed/i)).toBeInTheDocument();
    expect(screen.getByText(/ghcr\.io\/logshed\/logshed/i)).toBeInTheDocument();

    const dismissBtn = screen.getByRole('button', { name: /Dismiss/i });
    fireEvent.click(dismissBtn);
    expect(screen.queryByText('Repository Moved:')).not.toBeInTheDocument();
  });

  it('renders amber maintenance banner when maintenance window is active', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      on_demand_until: '2026-09-26T14:30:00Z',
    }));

    render(
      <Navbar
        activeTab="stream"
        onTabChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText(/Maintenance window active - alerts silenced until/i)).toBeInTheDocument();
    });

    expect(screen.getByRole('link', { name: 'Manage' })).toHaveAttribute('href', '/operations/maintenance');
  });

  it('opens the maintenance page from the Manage link without ending the window', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      on_demand_until: '2026-09-26T14:30:00Z',
    }));
    const setMaintSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow');
    const onTabChange = vi.fn();

    render(
      <Navbar
        activeTab="stream"
        onTabChange={onTabChange}
      />
    );

    const link = await screen.findByRole('link', { name: 'Manage' });
    fireEvent.click(link);

    expect(onTabChange).toHaveBeenCalledWith('rules');
    expect(window.location.pathname).toBe('/operations/maintenance');
    expect(setMaintSpy).not.toHaveBeenCalled();
    expect(screen.getByText(/Maintenance window active - alerts silenced until/i)).toBeInTheDocument();
    window.history.replaceState(null, '', '/');
  });

  it('does not render maintenance banner when maintenance window is inactive', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: false,
      until: null,
    }));

    render(
      <Navbar
        activeTab="stream"
        onTabChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(alertsApi.fetchMaintenanceWindow).toHaveBeenCalled();
    });

    expect(screen.queryByText(/Maintenance window active/i)).not.toBeInTheDocument();
  });

  it('renders multi-session maintenance banner with session count and drop errors text', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      active_sessions_count: 3,
      log_handling: 'drop_errors',
      sessions: [
        {
          session_id: 's-1',
          initiated_by: 'api_token: Backup Runner',
          reason: 'Nightly backup',
          log_handling: 'drop_errors',
          target_app: null,
          target_host: null,
          expires_at: '2026-09-26T14:30:00Z',
        },
      ],
    }));

    render(
      <Navbar
        activeTab="stream"
        onTabChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(screen.getByText(/Maintenance active \(3 sessions\) - alerts silenced until/i)).toBeInTheDocument();
    });
    // Inside a landmark, with its Manage link
    const notices = screen.getByRole('region', { name: 'Notices' });
    expect(notices).toHaveTextContent(/Maintenance active/);
    expect(within(notices).getByRole('link', { name: 'Manage' })).toBeInTheDocument();
  });

  it('correctly constructs maintenance banner text via getMaintenanceBannerText', () => {
    // Single session via API
    const singleApi = getMaintenanceBannerText(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      active_sessions_count: 1,
      log_handling: 'silence_alerts',
      sessions: [
        {
          session_id: 's-1',
          initiated_by: 'api_token: Home Assistant',
          reason: 'Snapshot',
          log_handling: 'silence_alerts',
          target_app: null,
          target_host: null,
          expires_at: '2026-09-26T14:30:00Z',
        },
      ],
    }));
    expect(singleApi).toContain('Maintenance active (API: Home Assistant) - alerts silenced until');

    // Multiple sessions
    const multi = getMaintenanceBannerText(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      active_sessions_count: 2,
      log_handling: 'silence_alerts',
      sessions: [],
    }));
    expect(multi).toContain('Maintenance active (2 sessions) - alerts silenced until');
  });

  it('names the targets when only windows with a target run', () => {
    const session = {
      session_id: 's-1', initiated_by: 'web_ui', reason: null, log_handling: 'silence_alerts',
      target_app: 'restic', target_host: 'nas', expires_at: '2026-09-26T14:30:00Z',
    };
    const text = getMaintenanceBannerText(makeMaintenanceWindowResponse({
      active: true, until: '2026-09-26T14:30:00Z', active_sessions_count: 1, log_handling: 'silence_alerts',
      silences_all_alerts: false, sessions: [session],
      schedules: [makeMaintenanceSchedule({ id: 'a', name: 'Router', enabled: true, recurrence: 'daily', start_time: '02:00', duration_minutes: 60, is_active: true, target_host: 'router' })],
    }));
    expect(text).toMatch(/^Maintenance on host nas, app restic; host router - its alerts held back until/);

    const everything = getMaintenanceBannerText(makeMaintenanceWindowResponse({
      active: true, until: '2026-09-26T14:30:00Z', active_sessions_count: 1, log_handling: 'silence_alerts',
      silences_all_alerts: true, sessions: [session],
    }));
    expect(everything).toContain('- alerts silenced until');
  });
});



describe('Navbar maintenance and health handling', () => {
  const okHealth = { status: 'ok', db: 'ok', queue_depth: 0, dropped_logs: 0, ingest_rate: 0 };

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('shows a Scheduled window link instead of Manage for schedule-only windows', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(okHealth);
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      schedule_name: 'Nightly',
      sessions: [],
    }));
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    await waitFor(() => {
      expect(screen.getByText(/Maintenance window active/i)).toBeInTheDocument();
    });
    expect(screen.queryByRole('link', { name: 'Manage' })).toBeNull();
    const onTabChange = vi.fn();
    cleanup();
    render(<Navbar activeTab="stream" onTabChange={onTabChange} />);
    const link = await screen.findByRole('link', { name: /Scheduled window/i });
    expect(link).toHaveAttribute('href', '/operations/maintenance');
    const popSpy = vi.fn();
    window.addEventListener('popstate', popSpy);
    const notPrevented = fireEvent.click(link);
    window.removeEventListener('popstate', popSpy);
    expect(notPrevented).toBe(false);
    expect(onTabChange).toHaveBeenCalledWith('rules');
    expect(window.location.pathname).toBe('/operations/maintenance');
    expect(popSpy).toHaveBeenCalled();
    window.history.replaceState(null, '', '/');
  });

  it.each([
    ['web_ui', '(web interface)'],
    ['admin: ben', '(web interface)'],
    ['mcp', '(MCP)'],
    ['MCP client', '(MCP)'],
    ['api_token: Backup', '(API: Backup)'],
  ])('maps initiated_by %s to %s in the banner', (initiatedBy, expected) => {
    const text = getMaintenanceBannerText(makeMaintenanceWindowResponse({
      active: true,
      until: '2026-09-26T14:30:00Z',
      active_sessions_count: 1,
      sessions: [
        {
          session_id: 's',
          initiated_by: initiatedBy,
          reason: '',
          log_handling: 'alerts_only',
          target_app: null,
          target_host: null,
          expires_at: '2026-09-26T14:30:00Z',
        },
      ],
    }));
    expect(text).toContain(expected);
    expect(text).not.toContain('API: web_ui');
    expect(text).not.toContain('API: mcp');
  });

  it('shows a degraded indicator when the health check throws', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockRejectedValue(new Error('Service Unavailable'));
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    expect(await screen.findByTestId('health-degraded')).toBeInTheDocument();
  });
});

describe('Navbar UDP lost figure', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  const renderWithHealth = async (udp: number | null | undefined) => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 7,
      ingest_rate: 1.0,
      ...(udp === undefined ? {} : { udp_receive_errors: udp }),
    });
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    await waitFor(() => expect(systemApi.fetchHealth).toHaveBeenCalled());
    await screen.findByText(/Lost:/);
  };

  it('shows the UDP lost figure, separate from Lost, when it is above 0', async () => {
    await renderWithHealth(1234);
    const udp = screen.getByTestId('udp-lost');
    expect(udp).toHaveTextContent('UDP lost: 1234');
    expect(tooltipOf(udp)).toContain('Not included in Lost');
    expect(screen.getByTestId('queue-lost')).toHaveTextContent('Lost: 7');
  });

  it('shows nothing for a null UDP figure', async () => {
    await renderWithHealth(null);
    expect(screen.queryByTestId('udp-lost')).toBeNull();
  });

  it('shows nothing for a UDP figure of 0', async () => {
    await renderWithHealth(0);
    expect(screen.queryByTestId('udp-lost')).toBeNull();
  });

  it('shows nothing when the field is missing', async () => {
    await renderWithHealth(undefined);
    expect(screen.queryByTestId('udp-lost')).toBeNull();
  });
});

describe('Navbar event loop lag', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
  });

  const healthWithLag = (p95: number) => ({
    status: 'ok',
    db: 'ok',
    queue_depth: 0,
    dropped_logs: 0,
    ingest_rate: 1.0,
    loop_lag_ms: 12,
    loop_lag_p95_ms: p95,
    loop_lag_max_ms: 900,
  });

  const advancePolls = async (count: number) => {
    for (let i = 0; i < count; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10000);
      });
    }
  };

  it('opens the ingestion health popover from the rate figure, with each figure and what loop lag means', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({ ...healthWithLag(40), queue_depth: 1234, dropped_logs: 7, udp_receive_errors: 3 });
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    const rate = (await screen.findByText('1.0 logs/s')).closest('button')!;
    expect(tooltipOf(rate)).toBe('Ingestion health');
    expect(rate).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(rate);
    const popover = screen.getByRole('dialog', { name: 'Ingestion health' });
    expect(rate).toHaveAttribute('aria-expanded', 'true');
    expect(within(popover).getByTestId('ingestion-status')).toHaveTextContent('Healthy');
    const figures = Array.from(popover.querySelectorAll('dt')).map((dt) => `${dt.textContent}: ${dt.nextElementSibling!.textContent}`);
    expect(figures).toEqual([
      'Rate: 1.0 logs/s',
      'Queue: 1,234 logs waiting',
      'Lost: 7 (queue full)',
      'UDP lost: 3 (receive buffer full)',
      'Loop lag: 12 ms now, 40 ms 95th percentile, 900 ms max',
    ]);
    expect(popover).toHaveTextContent(LOOP_LAG_HELP);

    // Esc closes it, puts focus back on the rate figure and is marked handled, so the Console's
    // histogram keeps its pinned bar
    expect(fireEvent.keyDown(document, { key: 'Escape' })).toBe(false);
    expect(screen.queryByRole('dialog', { name: 'Ingestion health' })).toBeNull();
    expect(rate).toHaveFocus();
  });

  it('closes the popover when the page changes (a phone\'s bottom tabs sit above its backdrop)', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(healthWithLag(0));
    const { rerender } = render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    fireEvent.click((await screen.findByText('1.0 logs/s')).closest('button')!);
    expect(screen.getByRole('dialog', { name: 'Ingestion health' })).toBeInTheDocument();
    rerender(<Navbar activeTab="rules" onTabChange={vi.fn()} />);
    expect(screen.queryByRole('dialog', { name: 'Ingestion health' })).toBeNull();
  });

  it('leaves loop lag and UDP lost out of the popover when the server does not report them', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({ ...healthWithLag(0), loop_lag_p95_ms: null, udp_receive_errors: null });
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    fireEvent.click((await screen.findByText('1.0 logs/s')).closest('button')!);
    const popover = screen.getByRole('dialog', { name: 'Ingestion health' });
    expect(Array.from(popover.querySelectorAll('dt')).map((dt) => dt.textContent)).toEqual(['Rate', 'Queue', 'Lost']);
    expect(popover).not.toHaveTextContent(LOOP_LAG_HELP);

    // A click outside closes it
    fireEvent.click(document.querySelector('#ingestion-health')!.previousElementSibling!);
    expect(screen.queryByRole('dialog', { name: 'Ingestion health' })).toBeNull();
  });

  it('says why LogShed is near its limit, or that the health check failed, in the popover', () => {
    const { unmount } = render(<IngestionHealth health={healthWithLag(80)} nearLimit="loop" />);
    fireEvent.click(screen.getByRole('button', { name: /logs\/s/ }));
    expect(screen.getByTestId('ingestion-status')).toHaveTextContent('Near its limit');
    expect(screen.getByRole('dialog', { name: 'Ingestion health' })).toHaveTextContent(getNearLimitTooltip('loop'));
    unmount();

    render(<IngestionHealth health={{ ...healthWithLag(0), status: 'degraded' }} nearLimit={null} />);
    fireEvent.click(screen.getByRole('button', { name: /logs\/s/ }));
    expect(screen.getByTestId('ingestion-status')).toHaveTextContent('Degraded');
    expect(screen.getByRole('dialog', { name: 'Ingestion health' })).toHaveTextContent('The health check failed');
  });

  it('shows the amber dot only after the 95th percentile stays above the threshold for 30 s, and clears it when it drops', async () => {
    const fetchSpy = vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(healthWithLag(LOOP_LAG_WARNING_MS + 50));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(
        <>
          <Navbar activeTab="stream" onTabChange={vi.fn()} />
          <NearLimitProbe />
        </>,
      );
      await screen.findByText('1.0 logs/s');
      await advancePolls(2);
      expect(screen.queryByTestId('health-near-limit')).toBeNull();
      expect(screen.getByTestId('near-limit-probe')).toHaveTextContent('none');

      await advancePolls(1);
      const dot = await screen.findByTestId('health-near-limit');
      expect(tooltipOf(dot)).toContain('near its processing limit');
      expect(screen.queryByTestId('health-degraded')).toBeNull();
      // The Console reads the same state for its note
      expect(screen.getByTestId('near-limit-probe')).toHaveTextContent('loop');

      fetchSpy.mockResolvedValue(healthWithLag(LOOP_LAG_WARNING_MS - 50));
      await advancePolls(1);
      await waitFor(() => expect(screen.queryByTestId('health-near-limit')).toBeNull());
      expect(screen.getByTestId('near-limit-probe')).toHaveTextContent('none');
    } finally {
      vi.useRealTimers();
    }
  });

  it('never shows the dot below the threshold, and starts the 30 s again after a dip', async () => {
    const high = healthWithLag(LOOP_LAG_WARNING_MS);
    const low = healthWithLag(LOOP_LAG_WARNING_MS - 1);
    const fetchSpy = vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(low);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
      await screen.findByText('1.0 logs/s');
      await advancePolls(5);
      expect(screen.queryByTestId('health-near-limit')).toBeNull();

      // High for 20 s, one low poll, then high again: 30 s are counted from the second rise
      fetchSpy.mockResolvedValue(high);
      await advancePolls(3);
      fetchSpy.mockResolvedValue(low);
      await advancePolls(1);
      fetchSpy.mockResolvedValue(high);
      await advancePolls(3);
      expect(screen.queryByTestId('health-near-limit')).toBeNull();
      await advancePolls(1);
      expect(await screen.findByTestId('health-near-limit')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Navbar full queue warning', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
  });

  const health = (queueDepth: number, droppedLogs: number, p95 = 5) => ({
    status: 'ok',
    db: 'ok',
    queue_depth: queueDepth,
    dropped_logs: droppedLogs,
    ingest_rate: 1.0,
    loop_lag_ms: 1,
    loop_lag_p95_ms: p95,
    loop_lag_max_ms: 20,
  });

  const advancePolls = async (count: number) => {
    for (let i = 0; i < count; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10000);
      });
    }
  };

  it('shows the dot when the queue stays at least half full for 30 s, and clears it when the queue drains', async () => {
    const fetchSpy = vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(health(QUEUE_WARNING_DEPTH, 0));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
      await screen.findByText('1.0 logs/s');
      await advancePolls(2);
      expect(screen.queryByTestId('health-near-limit')).toBeNull();

      await advancePolls(1);
      const dot = await screen.findByTestId('health-near-limit');
      expect(tooltipOf(dot)).toBe(getNearLimitTooltip('queue'));
      expect(tooltipOf(dot)).toContain('ingestion queue has held at least 5,000 logs');

      fetchSpy.mockResolvedValue(health(QUEUE_WARNING_DEPTH - 1, 0));
      await advancePolls(1);
      await waitFor(() => expect(screen.queryByTestId('health-near-limit')).toBeNull());
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the dot when Lost keeps growing although the queue looks short, and not for a Lost count that stays put', async () => {
    let dropped = 100;
    const fetchSpy = vi.spyOn(systemApi, 'fetchHealth').mockImplementation(async () => health(10, dropped));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
      await screen.findByText('1.0 logs/s');
      await advancePolls(5);
      expect(screen.queryByTestId('health-near-limit')).toBeNull();

      fetchSpy.mockImplementation(async () => {
        dropped += 500;
        return health(10, dropped);
      });
      await advancePolls(3);
      expect(screen.queryByTestId('health-near-limit')).toBeNull();
      await advancePolls(1);
      expect(await screen.findByTestId('health-near-limit')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('names both causes when the loop lag and the queue are both high', async () => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(health(10000, 0, LOOP_LAG_WARNING_MS));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
      await screen.findByText('1.0 logs/s');
      await advancePolls(3);
      const dot = await screen.findByTestId('health-near-limit');
      expect(tooltipOf(dot)).toBe(getNearLimitTooltip('both'));
      expect(tooltipOf(dot)).toContain('event loop has been running');
      expect(tooltipOf(dot)).toContain('ingestion queue has held');
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Navbar Lost counter', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  const renderWith = async (dropped: number, udp: number | undefined) => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: dropped,
      ingest_rate: 1.0,
      ...(udp === undefined ? {} : { udp_receive_errors: udp }),
    });
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    await waitFor(() => expect(systemApi.fetchHealth).toHaveBeenCalled());
    await screen.findByText('1.0 logs/s');
  };

  it('shows Lost with the queue-full tooltip when above 0, and no Dropped label', async () => {
    await renderWith(7, undefined);
    const lost = await screen.findByTestId('queue-lost');
    expect(lost).toHaveTextContent('Lost: 7');
    expect(tooltipOf(lost)).toContain('ingestion queue was full');
    expect(tooltipOf(lost)).toContain('Drop rules are counted separately');
    expect(screen.queryByText(/Dropped/)).toBeNull();
  });

  it('hides Lost when it is 0', async () => {
    await renderWith(0, undefined);
    expect(screen.queryByTestId('queue-lost')).toBeNull();
  });

  it('shows Lost and UDP lost on every screen size (no desktop-only class)', async () => {
    await renderWith(3, 9);
    const lost = await screen.findByTestId('queue-lost');
    const udp = screen.getByTestId('udp-lost');
    expect(lost.className.split(' ')).not.toContain('hidden');
    expect(udp.className.split(' ')).not.toContain('hidden');
  });
});

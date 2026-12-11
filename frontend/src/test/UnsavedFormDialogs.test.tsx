import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { renderWithQuery } from './queryClient.tsx';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ScheduleEditorModal } from '../components/alerts/ScheduleEditorModal.tsx';
import { HostAliasFormModal } from '../components/aliases/HostAliasFormModal.tsx';
import { DockerHostFormModal } from '../components/settings/DockerHostFormModal.tsx';
import { NotificationsCard } from '../components/settings/NotificationsCard.tsx';
import { ApiTokensTab } from '../components/settings/ApiTokensTab.tsx';
import * as notifApi from '../api/notifications.ts';
import * as tokensApi from '../api/tokens.ts';
import type { ApiToken, MaintenanceSchedule, NotificationChannel } from '../types.ts';
import { makeMaintenanceSchedule, makeNotificationChannel } from './apiFixtures.ts';
import { getByTooltip } from './tooltipQueries.ts';

// Form dialogs ask before Escape, X or Cancel throws away what was typed, as the alert rule dialog does

const escape = () => fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
const unsavedPrompt = () => screen.queryByRole('dialog', { name: 'Unsaved Changes' });

describe('Maintenance schedule dialog', () => {
  const schedule: MaintenanceSchedule = makeMaintenanceSchedule({
    id: 'sched-3',
    name: 'Nightly backup',
    recurrence: 'daily',
    start_time: '03:00',
    duration_minutes: 30,
    day_of_week: null,
    day_of_month: null,
    enabled: true,
    log_handling: 'silence_alerts',
    target_host: null,
    target_app: null,
  });

  const renderEditor = (scheduleToEdit: MaintenanceSchedule | null = null) => {
    const onClose = vi.fn();
    const onSave = vi.fn().mockResolvedValue(true);
    render(
      <ScheduleEditorModal
        scheduleToEdit={scheduleToEdit}
        onClose={onClose}
        onSave={onSave}
        availableHosts={['nas01', 'router']}
        availableApps={['restic']}
      />
    );
    return { onClose, onSave, name: screen.getByPlaceholderText('e.g. Weekly Server Maintenance') };
  };

  it('closes on Escape at once when nothing was changed', () => {
    const { onClose } = renderEditor(schedule);
    escape();
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(unsavedPrompt()).toBeNull();
  });

  it('asks on Escape after a change, and Keep Editing keeps what was typed', () => {
    const { onClose, name } = renderEditor();
    fireEvent.change(name, { target: { value: 'Patch Tuesday' } });
    escape();
    expect(onClose).not.toHaveBeenCalled();
    expect(unsavedPrompt()).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));
    expect(unsavedPrompt()).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByPlaceholderText('e.g. Weekly Server Maintenance')).toHaveValue('Patch Tuesday');
  });

  it('Discard Changes closes the dialog', () => {
    const { onClose, name } = renderEditor();
    fireEvent.change(name, { target: { value: 'Patch Tuesday' } });
    escape();
    fireEvent.click(screen.getByRole('button', { name: 'Discard Changes' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('asks on Cancel and on the close button after a change', () => {
    const { onClose, name } = renderEditor(schedule);
    fireEvent.change(name, { target: { value: 'Nightly backup, longer' } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(unsavedPrompt()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Close dialog' })[0]);
    expect(unsavedPrompt()).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('counts a host picked from the list as a change, and Escape in the open list closes only the list', () => {
    const { onClose } = renderEditor();
    fireEvent.click(screen.getByRole('button', { name: /^Host \(Optional\)/ }));
    fireEvent.click(screen.getByRole('button', { name: /^nas01/, pressed: false }));
    // The host list closed on the pick; open it again and close it with Escape
    fireEvent.click(screen.getByRole('button', { name: /^Host \(Optional\)/ }));
    escape();
    expect(screen.queryByPlaceholderText('Search or add host...')).toBeNull();
    expect(unsavedPrompt()).toBeNull();
    // A second Escape is for the dialog, which has a change
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('Host alias dialog', () => {
  const renderAlias = (editing = false) => {
    const onClose = vi.fn();
    render(
      <HostAliasFormModal
        initial={editing ? { ip: '10.0.0.5', alias: 'nas', notes: null } : { ip: '10.0.0.5' }}
        editing={editing}
        onClose={onClose}
        onSaved={vi.fn()}
      />
    );
    return { onClose };
  };

  it('closes on Escape at once when nothing was changed', () => {
    const { onClose } = renderAlias(true);
    escape();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('asks on Escape after a change; Keep Editing keeps it, Discard closes', () => {
    const { onClose } = renderAlias();
    fireEvent.change(screen.getByLabelText(/Friendly Host Alias/), { target: { value: 'proxmox-01' } });
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));
    expect(screen.getByLabelText(/Friendly Host Alias/)).toHaveValue('proxmox-01');

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(unsavedPrompt()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Discard Changes' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('Docker host dialog', () => {
  const renderHost = () => {
    const onClose = vi.fn();
    render(<DockerHostFormModal editingHost={null} onClose={onClose} onSaved={vi.fn()} />);
    return { onClose };
  };

  it('closes on Escape at once when nothing was changed', () => {
    const { onClose } = renderHost();
    escape();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('asks on Escape after a change; Keep Editing keeps it, Discard closes', () => {
    const { onClose } = renderHost();
    fireEvent.change(screen.getByPlaceholderText('e.g. Unraid Server'), { target: { value: 'Tower' } });
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));
    expect(screen.getByPlaceholderText('e.g. Unraid Server')).toHaveValue('Tower');

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Discard Changes' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('Notification target dialog', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(notifApi, 'fetchNotificationChannels').mockResolvedValue([
      { id: 7, name: 'Discord', url: 'discord://***', is_enabled: true } as never,
    ]);
  });

  const renderCard = async () => {
    render(
      <NotificationsCard
        settings={null}
        digestEnabled={false}
        onDigestEnabledChange={vi.fn()}
        digestChannelId={null}
        onDigestChannelIdChange={vi.fn()}
        digestScheduleTime="09:00"
        onDigestScheduleTimeChange={vi.fn()}
      />
    );
    await screen.findByText('Discord');
  };
  const targetDialog = () => screen.queryByRole('dialog', { name: /Notification Target/ });

  it('closes an unchanged edit on Escape at once', async () => {
    await renderCard();
    fireEvent.click(screen.getByRole('button', { name: 'Edit Discord' }));
    expect(targetDialog()).toBeInTheDocument();
    escape();
    expect(targetDialog()).toBeNull();
    expect(unsavedPrompt()).toBeNull();
  });

  it('asks on Escape after a change; Keep Editing keeps it, Discard closes', async () => {
    await renderCard();
    fireEvent.click(screen.getByText('New Target'));
    const name = screen.getByPlaceholderText(/e.g. Homelab Discord/);
    fireEvent.change(name, { target: { value: 'Ops Telegram' } });
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));
    expect(targetDialog()).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/e.g. Homelab Discord/)).toHaveValue('Ops Telegram');

    fireEvent.click(within(targetDialog()!).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Discard Changes' }));
    await waitFor(() => expect(targetDialog()).toBeNull());

    // Opened again, it starts empty and closes at once
    fireEvent.click(screen.getByText('New Target'));
    expect(screen.getByPlaceholderText(/e.g. Homelab Discord/)).toHaveValue('');
    escape();
    expect(targetDialog()).toBeNull();
  });
  it('does not ask on the next open after Escape during a save that then succeeds', async () => {
    await renderCard();
    let finish: (value: NotificationChannel) => void = () => {};
    vi.spyOn(notifApi, 'createNotificationChannel').mockReturnValue(new Promise((resolve) => (finish = resolve)));
    fireEvent.click(screen.getByText('New Target'));
    fireEvent.change(screen.getByPlaceholderText(/e.g. Homelab Discord/), { target: { value: 'Ops Telegram' } });
    fireEvent.change(screen.getByPlaceholderText(/discord:\/\/webhook_id/), { target: { value: 'tgram://bot/chat' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create Target' }));
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    finish(makeNotificationChannel({ id: 8, name: 'Ops Telegram', url: 'tgram://***', is_enabled: true }));
    await waitFor(() => expect(targetDialog()).toBeNull());

    fireEvent.click(screen.getByText('New Target'));
    expect(targetDialog()).toBeInTheDocument();
    expect(unsavedPrompt()).toBeNull();
  });
});

describe('API token dialogs', () => {
  const token: ApiToken = {
    id: 4,
    name: 'Grafana',
    token_prefix: 'ls_live_4444...4444',
    scopes: ['logs:read'],
    created_at: '2026-10-09T10:00:00Z',
    expires_at: null,
    last_used_at: null,
    created_by: 'admin',
  };

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(tokensApi, 'fetchApiTokens').mockResolvedValue([token]);
  });

  const renderTab = async () => {
    renderWithQuery(<ApiTokensTab />);
    await screen.findByText('Active Tokens (1)');
  };

  it('Generate closes at once when untouched, and asks once a name is typed', async () => {
    await renderTab();
    fireEvent.click(screen.getByRole('button', { name: /Generate Token/i }));
    escape();
    expect(screen.queryByTestId('generate-token-modal')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Generate Token/i }));
    fireEvent.change(screen.getByLabelText(/Token Name/), { target: { value: 'Uptime Kuma' } });
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep Editing' }));
    expect(screen.getByLabelText(/Token Name/)).toHaveValue('Uptime Kuma');
    fireEvent.click(within(screen.getByTestId('generate-token-modal')).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Discard Changes' }));
    expect(screen.queryByTestId('generate-token-modal')).toBeNull();
  });

  it('Edit closes at once when untouched, and asks after a rename', async () => {
    await renderTab();
    fireEvent.click(getByTooltip(document.body, 'Edit Token'));
    escape();
    expect(screen.queryByTestId('edit-token-modal')).toBeNull();

    fireEvent.click(getByTooltip(document.body, 'Edit Token'));
    const modal = within(screen.getByTestId('edit-token-modal'));
    fireEvent.change(modal.getByLabelText(/Name/), { target: { value: 'Grafana Cloud' } });
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Discard Changes' }));
    expect(screen.queryByTestId('edit-token-modal')).toBeNull();
  });

  it('Edit does not ask on the next open after Escape during a save that then succeeds', async () => {
    await renderTab();
    let finish: (value: ApiToken) => void = () => {};
    vi.spyOn(tokensApi, 'updateApiToken').mockReturnValue(new Promise((resolve) => (finish = resolve)));
    fireEvent.click(getByTooltip(document.body, 'Edit Token'));
    const modal = within(screen.getByTestId('edit-token-modal'));
    fireEvent.change(modal.getByLabelText(/Name/), { target: { value: 'Grafana Cloud' } });
    fireEvent.click(modal.getByRole('button', { name: 'Save' }));
    escape();
    expect(unsavedPrompt()).toBeInTheDocument();
    finish({ ...token, name: 'Grafana Cloud' });
    await waitFor(() => expect(screen.queryByTestId('edit-token-modal')).toBeNull());

    fireEvent.click(getByTooltip(document.body, 'Edit Token'));
    expect(screen.getByTestId('edit-token-modal')).toBeInTheDocument();
    expect(unsavedPrompt()).toBeNull();
  });

  it('Edit closes at once on an unchanged custom-scope token', async () => {
    vi.spyOn(tokensApi, 'fetchApiTokens').mockResolvedValue([{ ...token, scopes: ['logs:read', 'alerts:read', 'maintenance:write'] }]);
    await renderTab();
    fireEvent.click(getByTooltip(document.body, 'Edit Token'));
    escape();
    expect(unsavedPrompt()).toBeNull();
    expect(screen.queryByTestId('edit-token-modal')).toBeNull();
  });
});

import { setShownPath } from '../utils/shownPath.ts';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { App } from '../App.tsx';
import * as settingsApi from '../api/settings.ts';
import * as aiApi from '../api/ai.ts';
import * as systemApi from '../api/system.ts';
import { chooseOption } from './selectDropdownHelpers.ts';
import { makeAiModelInfo, makeAiModelsResponse, makeSettingsUpdateResponse, makeSystemSettings } from './apiFixtures.ts';
import { getByTooltip } from './tooltipQueries.ts';

vi.mock('../context/AuthContext.tsx', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    setupRequired: false,
    isLoading: false,
    logout: vi.fn(),
  }),
}));

vi.mock('../components/logs/LiveLogStream.tsx', () => ({
  LiveLogStream: () => <div data-testid="live-log-stream">Console View Content</div>,
}));

vi.mock('../components/aliases/HostAliasManager.tsx', () => ({
  HostAliasManager: () => <div data-testid="host-alias-manager">Host Alias Content</div>,
}));

// A stand-in Storage page: its button makes an unsaved retention edit, saved by storageSave
const { storageSave } = vi.hoisted(() => ({ storageSave: vi.fn() }));
vi.mock('../components/storage/StoragePanel.tsx', () => {
  const StoragePanel = ({
    onUnsavedChange,
    saveTriggerRef,
  }: {
    onUnsavedChange?: (cards: string[]) => void;
    saveTriggerRef?: { current: (() => Promise<boolean>) | null };
  }) => (
    <div data-testid="storage-panel">
      Storage Content
      <button
        type="button"
        onClick={() => {
          if (saveTriggerRef) saveTriggerRef.current = storageSave;
          onUnsavedChange?.(['Log Retention Policy']);
        }}
      >
        Edit retention
      </button>
    </div>
  );
  return { StoragePanel, default: StoragePanel };
});

describe('UnsavedChangesGuard Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks();

    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });

    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      internal_log_level: 'WARNING',
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
    }));

    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'gemini',
      models: [
        makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' }),
      ],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
  });

  it('triggers confirmation modal when navigating away with unsaved settings', async () => {
    render(<App />);

    // Start on stream/console view
    expect(screen.getByTestId('live-log-stream')).toBeInTheDocument();

    // Navigate to Settings
    const settingsTabBtn = screen.getByRole('button', { name: /^Settings$/i });
    fireEvent.click(settingsTabBtn);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    // Make an edit
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^ERROR /);

    // Attempt to navigate to Storage tab
    const storageTabBtn = screen.getByRole('button', { name: /Storage/i });
    fireEvent.click(storageTabBtn);

    // Confirmation modal should appear and navigation should be blocked
    await waitFor(() => {
      expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
      expect(
        screen.getByText('You have unsaved changes in Settings: Application (Internal Application Logging). Leaving now will discard those edits.')
      ).toBeInTheDocument();
    });
    expect(screen.queryByTestId('storage-panel')).toBeNull();
  });

  it('stays on settings tab when "Keep Editing" is clicked', async () => {
    render(<App />);

    const settingsTabBtn = screen.getByRole('button', { name: /^Settings$/i });
    fireEvent.click(settingsTabBtn);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    // Make an edit
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^ERROR /);

    // Attempt to navigate to Console
    const consoleTabBtn = screen.getByRole('button', { name: /^Console$/i });
    fireEvent.click(consoleTabBtn);

    await waitFor(() => {
      expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    });

    // Click "Keep Editing"
    const keepEditingBtn = screen.getByRole('button', { name: /Keep Editing/i });
    fireEvent.click(keepEditingBtn);

    // Modal closes and user remains on Settings
    await waitFor(() => {
      expect(screen.queryByText('Unsaved Changes')).toBeNull();
    });
    expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    expect(screen.queryByTestId('live-log-stream')).toBeNull();
  });

  it('discards edits and navigates to target tab when "Discard & Leave" is clicked', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    render(<App />);

    const settingsTabBtn = screen.getByRole('button', { name: /^Settings$/i });
    fireEvent.click(settingsTabBtn);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    // Make an edit
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^ERROR /);

    // Attempt to navigate to Storage
    const storageTabBtn = screen.getByRole('button', { name: /Storage/i });
    fireEvent.click(storageTabBtn);

    await waitFor(() => {
      expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    });

    // Click "Discard & Leave"
    const discardLeaveBtn = screen.getByRole('button', { name: /Discard & Leave/i });
    fireEvent.click(discardLeaveBtn);

    // Navigates to Storage and does not call updateSettings
    await waitFor(() => {
      expect(screen.queryByText('Unsaved Changes')).toBeNull();
      expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
    });
    expect(updateSpy).not.toHaveBeenCalled();
  });

  it('saves changes and navigates to target tab when "Save & Continue" is clicked', async () => {
    const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));

    render(<App />);

    const settingsTabBtn = screen.getByRole('button', { name: /^Settings$/i });
    fireEvent.click(settingsTabBtn);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    // Make an edit
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^DEBUG /);

    // Attempt to navigate to Console
    const consoleTabBtn = screen.getByRole('button', { name: /^Console$/i });
    fireEvent.click(consoleTabBtn);

    await waitFor(() => {
      expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    });

    // Click "Save & Continue"
    const saveContinueBtn = screen.getByRole('button', { name: /Save & Continue/i });
    fireEvent.click(saveContinueBtn);

    // Settings are saved and navigation completes
    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          internal_log_level: 'DEBUG',
        })
      );
      expect(screen.queryByText('Unsaved Changes')).toBeNull();
      expect(screen.getByTestId('live-log-stream')).toBeInTheDocument();
    });
  });

  it('puts the shown Storage sub-tab back when a link out is held back for unsaved edits', async () => {
    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
    await screen.findByTestId('storage-panel');
    // As StoragePanel reports it on its Insights sub-tab
    setShownPath('/storage/insights');
    fireEvent.click(screen.getByRole('button', { name: 'Edit retention' }));

    // An Insights link to the Console (goToConsole): push, then popstate
    window.history.pushState(null, '', '/?source=nas');
    window.dispatchEvent(new PopStateEvent('popstate'));

    await waitFor(() => expect(screen.getByText('Unsaved Changes')).toBeInTheDocument());
    expect(window.location.pathname).toBe('/storage/insights');
    setShownPath(null);
  });

  it('Keep Editing leaves the address of the shown sub-tab as it was, with no new history entry', async () => {
    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
    await screen.findByTestId('storage-panel');
    // As StoragePanel reports and shows its Insights sub-tab
    window.history.replaceState(null, '', '/storage/insights');
    setShownPath('/storage/insights');
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Edit retention' }));
      const entries = window.history.length;

      // A tab click held back for the unsaved edit
      fireEvent.click(screen.getByRole('button', { name: /^Console$/i }));
      await waitFor(() => expect(screen.getByText('Unsaved Changes')).toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
      await waitFor(() => expect(screen.queryByText('Unsaved Changes')).toBeNull());
      expect(window.location.pathname).toBe('/storage/insights');
      expect(window.history.length).toBe(entries);
    } finally {
      setShownPath(null);
    }
  });

  it('intercepts brand logo click when unsaved changes exist', async () => {
    render(<App />);

    const settingsTabBtn = screen.getByRole('button', { name: /^Settings$/i });
    fireEvent.click(settingsTabBtn);

    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    });

    // Make an edit
    const select = screen.getByLabelText('Internal Log Severity Threshold');
    chooseOption(select, /^ERROR /);

    // Click brand logo (title="Go to Console")
    const brandLogo = getByTooltip(document.body, 'Go to Console');
    fireEvent.click(brandLogo);

    await waitFor(() => {
      expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('live-log-stream')).toBeNull();
  });

  describe('other sub-tabs and the Advanced tab', () => {
    beforeEach(() => {
      vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
        ai_provider: 'gemini',
        ai_model: 'gemini-3.7-flash',
        ai_api_key: '********',
        ai_base_url: null,
        internal_log_level: 'WARNING',
        retention_days: 14,
        max_retention_days: 30,
        has_ai_api_key: true,
        ai_timeout: 45,
        app_url: '',
        trusted_proxies: '',
        syslog_max_tcp_connections: 250,
        syslog_tcp_inactivity_timeout: 0,
      }));
    });

    const openSettings = async () => {
      fireEvent.click(screen.getByRole('button', { name: /^Settings$/i }));
      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
      });
    };

    it('asks before switching from Application to another sub-tab, and Discard & Leave leaves Settings clean', async () => {
      render(<App />);
      await openSettings();

      chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);
      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      expect(
        await screen.findByText(
          'You have unsaved changes in Application (Internal Application Logging).'
        )
      ).toBeInTheDocument();
      expect(screen.queryByText('Advanced System Settings')).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await waitFor(() => {
        expect(screen.getByText('Advanced System Settings')).toBeInTheDocument();
      });

      // Leaving Settings now goes straight to Storage because the Application edit was discarded
      fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
      await waitFor(() => {
        expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
      });
    });

    it('names every card with edits on the shown sub-tab in the leave question', async () => {
      render(<App />);
      await openSettings();
      // The previous test leaves the address on another sub-tab
      fireEvent.click(screen.getByRole('button', { name: /^Application$/i }));

      chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);
      fireEvent.click(screen.getByLabelText('Check for new versions'));

      fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
      expect(
        await screen.findByText(
          'You have unsaved changes in Settings: Application (Internal Application Logging, Version Updates). Leaving now will discard those edits.'
        )
      ).toBeInTheDocument();
    });

    it('Keep Editing leaves the address on the Advanced sub-tab, after a tab click or a Back held back', async () => {
      render(<App />);
      await openSettings();
      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      await waitFor(() => expect(screen.getByDisplayValue('45')).toBeInTheDocument());
      fireEvent.change(screen.getByDisplayValue('45'), { target: { value: '90' } });
      expect(window.location.pathname).toBe('/settings/advanced');
      const entries = window.history.length;

      fireEvent.click(screen.getByRole('button', { name: /^Console$/i }));
      await waitFor(() => expect(screen.getByText('Unsaved Changes')).toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
      await waitFor(() => expect(screen.queryByText('Unsaved Changes')).toBeNull());
      expect(window.location.pathname).toBe('/settings/advanced');
      expect(window.history.length).toBe(entries);

      // Back to a Console address, held back: the shown sub-tab's address comes back
      window.history.pushState(null, '', '/?source=nas');
      window.dispatchEvent(new PopStateEvent('popstate'));
      await waitFor(() => expect(screen.getByText('Unsaved Changes')).toBeInTheDocument());
      expect(window.location.pathname).toBe('/settings/advanced');
      fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
      await waitFor(() => expect(screen.queryByText('Unsaved Changes')).toBeNull());
      expect(window.location.pathname).toBe('/settings/advanced');
      expect(screen.getByDisplayValue('90')).toBeInTheDocument();
    });

    it('asks before leaving Settings with unsaved Advanced edits, and Save & Continue saves them', async () => {
      const updateSpy = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      render(<App />);
      await openSettings();

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      await waitFor(() => {
        expect(screen.getByDisplayValue('45')).toBeInTheDocument();
      });
      fireEvent.change(screen.getByDisplayValue('45'), { target: { value: '90' } });

      fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
      await waitFor(() => {
        expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
      });
      expect(screen.queryByTestId('storage-panel')).toBeNull();

      fireEvent.click(screen.getByRole('button', { name: /Save & Continue/i }));
      await waitFor(() => {
        expect(updateSpy).toHaveBeenCalledWith(expect.objectContaining({ ai_timeout: 90 }));
        expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
      });
    });

    it('switching away from an Advanced tab with unsaved edits asks first, and Discard & Leave switches', async () => {
      render(<App />);
      await openSettings();

      fireEvent.click(screen.getByRole('button', { name: /^Advanced$/i }));
      await waitFor(() => {
        expect(screen.getByDisplayValue('45')).toBeInTheDocument();
      });
      fireEvent.change(screen.getByDisplayValue('45'), { target: { value: '90' } });

      fireEvent.click(screen.getByRole('button', { name: /^Application$/i }));
      await waitFor(() => {
        expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
      });
      expect(screen.getByText('Advanced System Settings')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
      await waitFor(() => {
        expect(screen.queryByText('Unsaved Changes')).toBeNull();
      });
      expect(screen.getByDisplayValue('90')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /^Application$/i }));
      await waitFor(() => {
        expect(screen.getByText('Unsaved Changes')).toBeInTheDocument();
      });
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await waitFor(() => {
        expect(screen.queryByText('Advanced System Settings')).toBeNull();
        expect(screen.getByLabelText('Internal Log Severity Threshold')).toBeInTheDocument();
      });
    });
  });
});

describe('Unsaved changes guard keeps the URL of a link it held back', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.history.replaceState(null, '', '/');
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue({
      status: 'ok',
      db: 'ok',
      queue_depth: 0,
      dropped_logs: 0,
      ingest_rate: 0.0,
    });
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      ai_api_key: '********',
      ai_base_url: null,
      internal_log_level: 'WARNING',
      retention_days: 14,
      max_retention_days: 30,
      has_ai_api_key: true,
    }));
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'gemini',
      models: [makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' })],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
  });

  /** Opens Settings, makes an unsaved edit, then follows a link such as "View logs" on a host alias. */
  const followLinkWithUnsavedEdits = async (url: string) => {
    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: /^Settings$/i }));
    await waitFor(() => expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument());
    chooseOption(screen.getByLabelText('Internal Log Severity Threshold'), /^ERROR /);
    act(() => {
      window.history.pushState(null, '', url);
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    await waitFor(() => expect(screen.getByText('Unsaved Changes')).toBeInTheDocument());
    // While the prompt is open the address stays on Settings
    expect(window.location.pathname.startsWith('/settings')).toBe(true);
  };

  it('Discard & Leave opens the link with its filters', async () => {
    await followLinkWithUnsavedEdits('/?source=nas');
    fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
    await waitFor(() => expect(screen.getByTestId('live-log-stream')).toBeInTheDocument());
    expect(window.location.pathname + window.location.search).toBe('/?source=nas');
  });

  it('Save & Continue opens the link with its filters', async () => {
    vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
    await followLinkWithUnsavedEdits('/?source=nas&app=nginx');
    fireEvent.click(screen.getByRole('button', { name: /Save & Continue/i }));
    await waitFor(() => expect(screen.getByTestId('live-log-stream')).toBeInTheDocument());
    expect(window.location.pathname + window.location.search).toBe('/?source=nas&app=nginx');
  });

  it('Keep Editing stays on Settings, and a later tab click goes to the plain tab path', async () => {
    await followLinkWithUnsavedEdits('/?source=nas');
    fireEvent.click(screen.getByRole('button', { name: /Keep Editing/i }));
    await waitFor(() => expect(screen.queryByText('Unsaved Changes')).toBeNull());
    expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
    expect(window.location.search).toBe('');

    // The held-back link is forgotten: a Navbar click afterwards does not reuse it
    fireEvent.click(screen.getByRole('button', { name: /^Console$/i }));
    await waitFor(() => expect(screen.getByText('Unsaved Changes')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
    await waitFor(() => expect(screen.getByTestId('live-log-stream')).toBeInTheDocument());
    expect(window.location.pathname + window.location.search).toBe('/');
  });

  // Every sub-tab but Application has its own address, which the page asked for must not be read as
  describe('from a sub-tab other than Application', () => {
    const editAdvanced = async () => {
      window.history.replaceState(null, '', '/settings/advanced');
      render(<App />);
      fireEvent.change(await screen.findByLabelText('Request Timeout (seconds)'), { target: { value: '90' } });
    };

    const editMcp = async () => {
      window.history.replaceState(null, '', '/settings/api-tokens');
      render(<App />);
      fireEvent.click(await screen.findByRole('checkbox', { name: 'Enable Model Context Protocol' }));
    };

    const editSecurity = async () => {
      window.history.replaceState(null, '', '/settings/security');
      render(<App />);
      fireEvent.change(await screen.findByLabelText('Trusted Reverse Proxies'), { target: { value: '10.0.0.1' } });
    };

    const goTo = (url: string) =>
      act(() => {
        window.history.pushState(null, '', url);
        window.dispatchEvent(new PopStateEvent('popstate'));
      });

    const address = () => window.location.pathname + window.location.search;

    it.each([
      ['Advanced', editAdvanced, '/settings/advanced'],
      ['API & MCP Access', editMcp, '/settings/api-tokens'],
      ['Security', editSecurity, '/settings/security'],
    ])('Discard & Leave on %s opens the page that was asked for', async (_name, edit, path) => {
      await edit();
      goTo('/?q=x');
      expect(await screen.findByText(/^You have unsaved changes in Settings: .* Leaving now will discard/)).toBeInTheDocument();
      expect(address()).toBe(path);
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      expect(await screen.findByTestId('live-log-stream')).toBeInTheDocument();
      expect(address()).toBe('/?q=x');
    });

    it.each([
      ['Advanced', editAdvanced, { ai_timeout: 90 }],
      ['API & MCP Access', editMcp, { enable_mcp: expect.any(Boolean) }],
      ['Security', editSecurity, { trusted_proxies: '10.0.0.1' }],
    ])('Save & Continue on %s saves, then opens the page that was asked for', async (_name, edit, saved) => {
      const update = vi.spyOn(settingsApi, 'updateSettings').mockResolvedValue(makeSettingsUpdateResponse({ status: 'ok' }));
      await edit();
      goTo('/?q=x');
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      expect(await screen.findByTestId('live-log-stream')).toBeInTheDocument();
      expect(update).toHaveBeenCalledWith(expect.objectContaining(saved));
      expect(address()).toBe('/?q=x');
    });

    it('Keep Editing stays on the sub-tab with its address and edits', async () => {
      await editAdvanced();
      goTo('/?q=x');
      fireEvent.click(await screen.findByRole('button', { name: /Keep Editing/i }));
      await waitFor(() => expect(screen.queryByText('Unsaved Changes')).toBeNull());
      expect(address()).toBe('/settings/advanced');
      expect(screen.getByLabelText('Request Timeout (seconds)')).toHaveValue(90);
    });

    it.each(['/settings/security', '/sources', '/aliases'])('Back to %s still asks as a sub-tab change', async (path) => {
      await editAdvanced();
      goTo(path);
      expect(await screen.findByText('You have unsaved changes in Advanced System Settings.')).toBeInTheDocument();
      expect(address()).toBe('/settings/advanced');
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await waitFor(() => expect(screen.queryByText('Advanced System Settings')).toBeNull());
      expect(address()).toBe(path === '/settings/security' ? path : '/settings/sources');
    });

    it('Back out of Settings while the sub-tab question is open replaces it with one question', async () => {
      await editAdvanced();
      goTo('/settings/security');
      expect(await screen.findByText('You have unsaved changes in Advanced System Settings.')).toBeInTheDocument();
      goTo('/?q=x');
      expect(await screen.findByText(/^You have unsaved changes in Settings: /)).toBeInTheDocument();
      expect(screen.getAllByText('Unsaved Changes')).toHaveLength(1);
    });

    it('another sub-tab asked for while the question on leaving is open replaces it with one question', async () => {
      await editAdvanced();
      goTo('/?q=x');
      expect(await screen.findByText(/^You have unsaved changes in Settings: /)).toBeInTheDocument();
      goTo('/settings/security');
      expect(await screen.findByText('You have unsaved changes in Advanced System Settings.')).toBeInTheDocument();
      expect(screen.getAllByText('Unsaved Changes')).toHaveLength(1);
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await waitFor(() => expect(address()).toBe('/settings/security'));
    });

    it('a sub-tab save that ends after leaving Settings does not change the address', async () => {
      let finishSave = () => {};
      vi.spyOn(settingsApi, 'updateSettings').mockImplementation(
        () => new Promise((resolve) => { finishSave = () => resolve(makeSettingsUpdateResponse({ status: 'ok' })); })
      );
      await editAdvanced();
      goTo('/settings/security');
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      goTo('/?q=x');
      expect(await screen.findByText(/^You have unsaved changes in Settings: /)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      expect(await screen.findByTestId('live-log-stream')).toBeInTheDocument();
      const push = vi.spyOn(window.history, 'pushState');
      await act(async () => {
        finishSave();
        // Lets the steps after the save run
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(push).not.toHaveBeenCalled();
      push.mockRestore();
      expect(address()).toBe('/?q=x');
    });

    it('Manage on the maintenance banner asks once and opens the maintenance schedules', async () => {
      await editAdvanced();
      // What the link does: a tab change, then its own address
      fireEvent.click(screen.getByRole('button', { name: /^Operations$/i }));
      goTo('/operations/maintenance');
      expect(await screen.findAllByText('Unsaved Changes')).toHaveLength(1);
      fireEvent.click(screen.getByRole('button', { name: /Discard & Leave/i }));
      await waitFor(() => expect(address()).toBe('/operations/maintenance'));
    });
  });

  describe('Storage', () => {
    const editRetention = async () => {
      render(<App />);
      fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
      fireEvent.click(await screen.findByRole('button', { name: 'Edit retention' }));
    };

    it('asks before leaving Storage with an unsaved retention, naming the card', async () => {
      await editRetention();
      fireEvent.click(screen.getByRole('button', { name: /^Settings$/i }));
      expect(
        await screen.findByText('You have unsaved changes in Storage: Log Retention Policy. Leaving now will discard those edits.')
      ).toBeInTheDocument();
      expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
    });

    it('warns on reload or close only while the retention is unsaved', async () => {
      render(<App />);
      fireEvent.click(screen.getByRole('button', { name: /Storage/i }));
      const before = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(before);
      expect(before.defaultPrevented).toBe(false);

      fireEvent.click(await screen.findByRole('button', { name: 'Edit retention' }));
      const after = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(after);
      expect(after.defaultPrevented).toBe(true);
    });

    it('Save & Continue saves the retention, then leaves', async () => {
      storageSave.mockResolvedValue(true);
      await editRetention();
      fireEvent.click(screen.getByRole('button', { name: /^Settings$/i }));
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
      });
      expect(storageSave).toHaveBeenCalledTimes(1);
    });

    it('a save that does not go through closes the question and stays on Storage', async () => {
      storageSave.mockResolvedValue(false);
      await editRetention();
      fireEvent.click(screen.getByRole('button', { name: /^Settings$/i }));
      fireEvent.click(await screen.findByRole('button', { name: /Save & Continue/i }));
      await waitFor(() => {
        expect(screen.queryByText('Unsaved Changes')).toBeNull();
      });
      expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
    });
  });
});

import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { App, pathToTab, tabToPath } from '../App.tsx';
import * as settingsApi from '../api/settings.ts';
import * as aiApi from '../api/ai.ts';
import * as systemApi from '../api/system.ts';
import { makeAiModelInfo, makeAiModelsResponse, makeSystemSettings, makeVersionInfo } from './apiFixtures.ts';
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
  LiveLogStream: ({ resetSignal }: { resetSignal?: number }) => (
    <div data-testid="live-log-stream" data-reset-signal={String(resetSignal ?? 0)}>
      Console View Content
    </div>
  ),
}));

vi.mock('../components/aliases/HostAliasManager.tsx', () => ({
  HostAliasManager: () => <div data-testid="host-alias-manager">Host Alias Content</div>,
}));

vi.mock('../components/storage/StoragePanel.tsx', () => {
  const StoragePanel = () => <div data-testid="storage-panel">Storage Content</div>;
  return { StoragePanel, default: StoragePanel };
});

vi.mock('../components/alerts/AlertsPanel.tsx', () => {
  const AlertsPanel = () => <div data-testid="alerts-panel">Alerts Content</div>;
  return { AlertsPanel, default: AlertsPanel };
});

describe('URL Routing and History API Synchronization', () => {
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
      retention_overridden: false,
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

  afterEach(() => {
    window.history.pushState(null, '', '/');
  });

  describe('Route helper mapping', () => {
    it('maps pathname to corresponding AppTab', () => {
      expect(pathToTab('/')).toBe('stream');
      expect(pathToTab('/console')).toBe('stream');
      expect(pathToTab('/aliases')).toBe('settings');
      expect(pathToTab('/aliases/')).toBe('settings');
      expect(pathToTab('/sources')).toBe('settings');
      expect(pathToTab('/sources/')).toBe('settings');
      expect(pathToTab('/storage')).toBe('storage');
      expect(pathToTab('/operations')).toBe('rules');
      expect(pathToTab('/operations/rules')).toBe('rules');
      expect(pathToTab('/operations/drop-rules')).toBe('rules');
      expect(pathToTab('/operations/severity-rules')).toBe('rules');
      expect(pathToTab('/operations/maintenance')).toBe('rules');
      expect(pathToTab('/operations/history')).toBe('rules');
      expect(pathToTab('/rules')).toBe('rules');
      expect(pathToTab('/rules/rules')).toBe('rules');
      expect(pathToTab('/rules/presets')).toBe('rules');
      expect(pathToTab('/rules/quick-rules')).toBe('rules');
      expect(pathToTab('/rules/history')).toBe('rules');
      expect(pathToTab('/settings')).toBe('settings');
      expect(pathToTab('/settings/app')).toBe('settings');
      expect(pathToTab('/settings/sources')).toBe('settings');
      expect(pathToTab('/settings/aliases')).toBe('settings');
      expect(pathToTab('/settings/advanced')).toBe('settings');
      expect(pathToTab('/unknown-path')).toBe('stream');
    });

    it('maps AppTab to canonical URL path', () => {
      expect(tabToPath('stream')).toBe('/');
      expect(tabToPath('storage')).toBe('/storage');
      expect(tabToPath('rules')).toBe('/operations');
      expect(tabToPath('settings')).toBe('/settings');
    });
  });

  describe('App history synchronization', () => {
    it('initializes on settings tab when URL pathname is /settings', async () => {
      window.history.pushState(null, '', '/settings');
      render(<App />);

      await waitFor(() => {
        expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();
      });
      expect(screen.queryByTestId('live-log-stream')).toBeNull();
    });

    it('initializes on storage tab when URL pathname is /storage', async () => {
      window.history.pushState(null, '', '/storage');
      render(<App />);

      await waitFor(() => {
        expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
      });
    });

    it('initializes on settings aliases sub-tab when URL pathname is /aliases (backward compatibility)', async () => {
      window.history.pushState(null, '', '/aliases');
      render(<App />);

      await waitFor(() => {
        expect(screen.getByTestId('host-alias-manager')).toBeInTheDocument();
      });
    });

    it('initializes on operations tab when URL pathname is /operations/history or legacy /rules/history', async () => {
      window.history.pushState(null, '', '/operations/history');
      const { unmount } = render(<App />);

      await waitFor(() => {
        expect(screen.getByTestId('alerts-panel')).toBeInTheDocument();
      });
      unmount();

      window.history.pushState(null, '', '/rules/history');
      render(<App />);

      await waitFor(() => {
        expect(screen.getByTestId('alerts-panel')).toBeInTheDocument();
      });
    });

    it('updates URL pathname when user clicks navigation tabs', async () => {
      window.history.pushState(null, '', '/');
      const pushStateSpy = vi.spyOn(window.history, 'pushState');

      render(<App />);
      expect(screen.getByTestId('live-log-stream')).toBeInTheDocument();

      // Click Operations tab
      const operationsBtn = screen.getByRole('button', { name: /^Operations$/i });
      await act(async () => {
        fireEvent.click(operationsBtn);
      });

      expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/operations');
      expect(screen.getByTestId('alerts-panel')).toBeInTheDocument();

      // Click Storage tab
      const storageBtn = screen.getByRole('button', { name: /^Storage$/i });
      await act(async () => {
        fireEvent.click(storageBtn);
      });

      expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/storage');
      expect(screen.getByTestId('storage-panel')).toBeInTheDocument();

      // Click Settings tab
      const settingsBtn = screen.getByRole('button', { name: /^Settings$/i });
      await act(async () => {
        fireEvent.click(settingsBtn);
      });

      expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/settings');
      expect(screen.getByRole('heading', { level: 2, name: /^Settings \/ / })).toBeInTheDocument();

      // Click Brand logo to return to console stream
      const brandLogo = getByTooltip(document.body, 'Go to Console');
      await act(async () => {
        fireEvent.click(brandLogo);
      });

      expect(pushStateSpy).toHaveBeenCalledWith(null, '', '/');
      expect(screen.getByTestId('live-log-stream')).toBeInTheDocument();

      // Clicking the brand logo while already on Console triggers a Console reset
      const resetLogo = getByTooltip(document.body, 'Reset Console');
      expect(screen.getByTestId('live-log-stream')).toHaveAttribute('data-reset-signal', '0');
      await act(async () => {
        fireEvent.click(resetLogo);
      });
      expect(screen.getByTestId('live-log-stream')).toHaveAttribute('data-reset-signal', '1');

      // Clicking the Console tab button itself does not trigger the logo reset
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: /^Console$/i }));
      });
      expect(screen.getByTestId('live-log-stream')).toHaveAttribute('data-reset-signal', '1');
    });

    it('switches tabs on popstate event (browser back and forward navigation)', async () => {
      window.history.pushState(null, '', '/');
      render(<App />);
      expect(screen.getByTestId('live-log-stream')).toBeInTheDocument();

      // Simulate user navigating to /storage via browser back/forward
      act(() => {
        window.history.pushState(null, '', '/storage');
        window.dispatchEvent(new PopStateEvent('popstate'));
      });

      await waitFor(() => {
        expect(screen.getByTestId('storage-panel')).toBeInTheDocument();
      });

      // Simulate user navigating to /aliases (backward compatibility redirects to settings aliases)
      act(() => {
        window.history.pushState(null, '', '/aliases');
        window.dispatchEvent(new PopStateEvent('popstate'));
      });

      await waitFor(() => {
        expect(screen.getByTestId('host-alias-manager')).toBeInTheDocument();
      });
    });
  });

  describe('Dynamic browser title for beta / prerelease builds', () => {
    beforeEach(() => {
      document.title = 'LogShed';
    });

    it('sets document.title with version bracketed for prerelease versions', async () => {
      vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
        current_version: '1.2.0-beta.1',
        latest_version: '1.2.0-beta.1',
        update_available: false,
      }));

      render(<App />);

      await waitFor(() => {
        expect(document.title).toBe('LogShed [1.2.0-beta.1]');
      });
    });

    it('retains clean LogShed title for stable versions without hyphen', async () => {
      vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
        current_version: '1.2.0',
        latest_version: '1.2.0',
        update_available: false,
      }));

      render(<App />);

      await waitFor(() => {
        expect(document.title).toBe('LogShed');
      });
    });
  });

  describe('Browser title of the demo page', () => {
    afterEach(() => {
      document.title = '';
    });

    it('keeps the title the page was loaded with', async () => {
      document.title = 'LogShed - DEMO';
      vi.spyOn(systemApi, 'fetchVersion').mockResolvedValue(makeVersionInfo({
        current_version: '1.2.0',
        latest_version: '1.2.0',
        update_available: false,
      }));

      render(<App />);

      await waitFor(() => {
        expect(systemApi.fetchVersion).toHaveBeenCalled();
      });
      expect(document.title).toBe('LogShed - DEMO');
    });
  });

  describe('Skip to log list link', () => {
    it('renders Skip to log list on the Console and moves focus to #console-log-list', async () => {
      window.history.replaceState({}, '', '/');
      render(<App />);
      const skip = await screen.findByRole('link', { name: 'Skip to log list' });
      expect(skip).toHaveAttribute('href', '#console-log-list');

      // Simulate the target list element existing (LiveLogStream is mocked in Routing.test.tsx)
      const target = document.createElement('div');
      target.id = 'console-log-list';
      target.tabIndex = 0;
      document.body.appendChild(target);
      try {
        fireEvent.click(skip);
        expect(document.activeElement).toBe(target);
      } finally {
        target.remove();
      }
    });

    it('does not render Skip to log list on non-Console tabs', async () => {
      window.history.replaceState({}, '', '/storage');
      render(<App />);
      await screen.findByRole('heading', { level: 1, name: 'Storage' });
      expect(screen.queryByRole('link', { name: 'Skip to log list' })).toBeNull();
    });
  });
});

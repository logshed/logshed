import React, { useState, useRef, useEffect, useCallback } from 'react';
import { RefreshCw } from 'lucide-react';
import { useAuth } from './context/AuthContext.tsx';
import { AliasProvider } from './context/AliasContext.tsx';
import { QueryProvider } from './api/queryClient.tsx';
import { Navbar } from './components/common/Navbar.tsx';
import { MobileDockProvider } from './components/common/MobileBottomDock.tsx';
import { UnsavedChangesModal } from './components/common/UnsavedChangesModal.tsx';
import { LoginForm } from './components/auth/LoginForm.tsx';
import { SetupModal } from './components/auth/SetupModal.tsx';
import { LiveLogStream } from './components/logs/LiveLogStream.tsx';
import { LoadingSpinner } from './components/common/LoadingSpinner.tsx';

const StoragePanel = React.lazy(() => import('./components/storage/StoragePanel'));
const AlertsPanel = React.lazy(() => import('./components/alerts/AlertsPanel'));
const SettingsPanel = React.lazy(() => import('./components/settings/SettingsPanel'));
const AiAnalysisModal = React.lazy(() => import('./components/ai/AiAnalysisModal'));
import { LogEntry, AppTab, SettingsSubTab } from './types.ts';
import { LogShedLogo } from './components/common/LogShedLogo.tsx';
import { useMediaQuery } from './utils/hooks.ts';
import { usePullToRefresh } from './utils/usePullToRefresh.ts';
import { reloadPage } from './utils/reloadPage.ts';
import { isSettingsPath } from './utils/settingsPath.ts';
import { shownPath } from './utils/shownPath.ts';
import { fetchVersion } from './api/system.ts';

export const pathToTab = (pathname: string): AppTab => {
  const clean = pathname.replace(/\/+$/, '').toLowerCase();
  if (isSettingsPath(clean)) return 'settings';
  if (clean === '/storage' || clean.startsWith('/storage/')) return 'storage';
  if (clean === '/operations' || clean.startsWith('/operations/')) return 'rules';
  if (clean === '/rules' || clean.startsWith('/rules/')) return 'rules';
  return 'stream';
};

// The page's <h1>, read by screen readers; the navbar shows the same names
const PAGE_TITLES: Record<AppTab, string> = {
  stream: 'Console',
  rules: 'Operations',
  storage: 'Storage',
  settings: 'Settings',
};

export const tabToPath = (tab: AppTab): string => {
  switch (tab) {
    case 'storage':
      return '/storage';
    case 'rules':
      return '/operations';
    case 'settings':
      return '/settings';
    case 'stream':
    default:
      return '/';
  }
};

export const App: React.FC = () => {
  const { isAuthenticated, setupRequired, isLoading } = useAuth();
  const [activeTab, setActiveTab] = useState<AppTab>(() => pathToTab(window.location.pathname));
  const [aiSelectedLogs, setAiSelectedLogs] = useState<LogEntry[]>([]);
  const [pendingSettingsSubTab, setPendingSettingsSubTab] = useState<SettingsSubTab | null>(null);
  const [clearSelectionSignal, setClearSelectionSignal] = useState<number>(0);
  const [consoleResetSignal, setConsoleResetSignal] = useState<number>(0);
  // The sub-tab the Console's first-run card asked for applies only to the visit it started
  const clearSettingsHandOffs = useCallback(() => {
    setPendingSettingsSubTab(null);
  }, []);
  const isMobile = useMediaQuery('(max-width: 767px)');
  const mainRef = useRef<HTMLElement | null>(null);

  const {
    pullDistance,
    isPulling,
    hasReachedThreshold,
    isRefreshing,
    touchHandlers: pullTouchHandlers,
  } = usePullToRefresh({
    onRefresh: () => {
      reloadPage();
    },
    threshold: 55,
    disabled: !isMobile,
  });

  // Unsaved changes guard: Settings and Storage report where their unsaved edits are (only the shown
  // page is mounted, so they belong to it), and leaving the page asks first
  const [unsavedPlaces, setUnsavedPlaces] = useState<string[]>([]);
  const hasUnsaved = unsavedPlaces.length > 0;
  const [pendingTab, setPendingTab] = useState<AppTab | null>(null);
  const saveUnsavedTriggerRef = useRef<(() => Promise<boolean>) | null>(null);
  // Full URL of a link the guard held back (for example "View logs" opens /?source=<alias>), so
  // leaving afterwards keeps its filters; null for a plain tab change
  const pendingUrlRef = useRef<string | null>(null);

  // Synchronize browser history and popstate navigation
  useEffect(() => {
    const handlePopState = () => {
      const nextTab = pathToTab(window.location.pathname);
      if (hasUnsaved && nextTab !== activeTab) {
        pendingUrlRef.current = window.location.pathname + window.location.search + window.location.hash;
        window.history.pushState(null, '', shownPath() ?? tabToPath(activeTab));
        setPendingTab(nextTab);
        return;
      }
      // A question still open about leaving gives way: the page shown has the address again, and asks
      // for itself about a sub-tab change
      pendingUrlRef.current = null;
      setPendingTab(null);
      if (nextTab !== 'settings') clearSettingsHandOffs();
      setActiveTab(nextTab);
    };

    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [activeTab, hasUnsaved, clearSettingsHandOffs]);

  // Reloading or closing the page with unsaved Storage edits asks first (Settings asks for its own)
  const storageUnsaved = activeTab === 'storage' && hasUnsaved;
  useEffect(() => {
    if (!storageUnsaved) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
      return '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [storageUnsaved]);

  // Dynamic browser title for beta / prerelease builds (e.g. LogShed [1.2.0-beta.1])
  const titleSetRef = useRef<boolean>(false);
  useEffect(() => {
    if (!isAuthenticated || titleSetRef.current) return;
    titleSetRef.current = true;
    // The page's own title is the base, so the demo build keeps "LogShed - DEMO".
    const baseTitle = document.title || 'LogShed';

    fetchVersion()
      .then((data) => {
        if (data.current_version && data.current_version.includes('-')) {
          document.title = `${baseTitle} [${data.current_version}]`;
        } else {
          document.title = baseTitle;
        }
      })
      .catch(() => {
        // Fall back to default title on error
      });
  }, [isAuthenticated]);

  if (isLoading) {
    return (
      <div className="min-h-screen bg-canvas flex flex-col items-center justify-center text-fg-muted font-mono text-xs space-y-3">
        <LogShedLogo className="w-8 h-8 text-accent-500 animate-pulse" />
        <span>Loading LogShed...</span>
      </div>
    );
  }

  if (setupRequired) {
    return <SetupModal />;
  }

  if (!isAuthenticated) {
    return <LoginForm />;
  }

  const handleOpenAiModal = (logs: LogEntry[]) => {
    setAiSelectedLogs(logs);
  };

  // First-run card in the Console: "Set up Docker hosts" opens Settings on the Sources tab
  const handleOpenSourcesSettings = () => {
    setPendingSettingsSubTab('sources');
    handleTabChange('settings');
  };

  const handleTabChange = (nextTab: AppTab) => {
    if (hasUnsaved && nextTab !== activeTab) {
      pendingUrlRef.current = null;
      setPendingTab(nextTab);
      return;
    }
    if (nextTab !== 'settings') {
      clearSettingsHandOffs();
    }
    setActiveTab(nextTab);
    const targetPath = tabToPath(nextTab);
    if (window.location.pathname !== targetPath) {
      window.history.pushState(null, '', targetPath);
    }
  };

  const handleLogoClick = () => {
    if (activeTab === 'stream') {
      setConsoleResetSignal((prev) => prev + 1);
      return;
    }
    handleTabChange('stream');
  };

  // The unsaved changes prompt was answered: stay on Settings (target null) or leave for the tab,
  // at the held-back link's full URL when there was one
  const finishPendingNavigation = (target: AppTab | null) => {
    const pendingUrl = pendingUrlRef.current;
    pendingUrlRef.current = null;
    setPendingTab(null);
    if (!target) {
      // Back to the shown sub-tab's address (a held-back Back or link changed it), else nothing to do
      const currentPath = shownPath() ?? tabToPath(activeTab);
      if (window.location.pathname !== currentPath) {
        window.history.pushState(null, '', currentPath);
      }
      return;
    }
    setUnsavedPlaces([]);
    if (target !== 'settings') clearSettingsHandOffs();
    setActiveTab(target);
    const targetUrl = pendingUrl || tabToPath(target);
    if (window.location.pathname + window.location.search + window.location.hash !== targetUrl) {
      window.history.pushState(null, '', targetUrl);
    }
  };

  return (
    <QueryProvider>
    <AliasProvider>
    <MobileDockProvider mainRef={mainRef}>
      <div className="h-dvh max-h-dvh w-full max-w-full bg-canvas text-fg flex flex-col overflow-hidden select-text">
      {activeTab === 'stream' && (
        <a
          href="#console-log-list"
          onClick={(e) => {
            const target = document.getElementById('console-log-list');
            if (target) {
              e.preventDefault();
              target.focus();
            }
          }}
          className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:px-3 focus:py-1.5 focus:rounded-sm focus:bg-accent-700 focus:text-on-fill focus:text-xs focus:font-medium focus:shadow-lg focus:outline-hidden focus:ring-2 focus:ring-accent-400"
        >
          Skip to log list
        </a>
      )}
      {/* Mobile Pull-to-Refresh Indicator */}
      {isMobile && (isPulling || isRefreshing) && (
        <div
          style={{ transform: `translateY(${Math.min(pullDistance, 45)}px)` }}
          className="fixed top-0 inset-x-0 flex items-center justify-center pointer-events-none z-50 transition-transform duration-75"
        >
          <div className="bg-surface/95 border border-line-strong rounded-full px-3.5 py-1 text-xs flex items-center gap-1.5 shadow-xl text-fg backdrop-blur-xs">
            <RefreshCw
              className={`w-3.5 h-3.5 text-accent-400 ${
                isRefreshing || hasReachedThreshold ? 'animate-spin' : ''
              }`}
              style={{
                transform: isRefreshing ? undefined : `rotate(${pullDistance * 5}deg)`,
              }}
            />
            <span className="font-mono text-[11px]">
              {isRefreshing
                ? 'Refreshing...'
                : hasReachedThreshold
                ? 'Release to refresh'
                : 'Pull down to refresh'}
            </span>
          </div>
        </div>
      )}

      {/* Top Fixed Navbar & Mobile Bottom Navigation */}
      <Navbar
        activeTab={activeTab}
        onTabChange={handleTabChange}
        onLogoClick={handleLogoClick}
        pullTouchHandlers={pullTouchHandlers}
      />

      {/* Main Content Area */}
      <main
        ref={mainRef}
        className={`flex-1 min-h-0 relative ${
          activeTab === 'stream'
            ? 'overflow-hidden flex flex-col pb-[calc(3.75rem+env(safe-area-inset-bottom))]'
            : 'overflow-y-auto overflow-x-hidden scrollbar-gutter-stable md:tabs-stick:scroll-pt-24 pb-[calc(7rem+env(safe-area-inset-bottom))] scroll-pb-[calc(7rem+env(safe-area-inset-bottom))] md:scroll-pb-0'
        } md:pb-0`}
      >
        <h1 className="sr-only">{PAGE_TITLES[activeTab]}</h1>
        {activeTab === 'stream' && (
          <LiveLogStream
            onDiagnoseAi={handleOpenAiModal}
            onOpenSourcesSettings={handleOpenSourcesSettings}
            clearSelectionSignal={clearSelectionSignal}
            resetSignal={consoleResetSignal}
            pullTouchHandlers={pullTouchHandlers}
          />
        )}

        <React.Suspense fallback={<LoadingSpinner />}>
          {activeTab === 'storage' && (
            <StoragePanel onUnsavedChange={setUnsavedPlaces} saveTriggerRef={saveUnsavedTriggerRef} />
          )}

          {activeTab === 'rules' && (
            <AlertsPanel
              onNavigateToSettings={() => handleTabChange('settings')}
            />
          )}

          {activeTab === 'settings' && (
            <SettingsPanel
              initialSubTab={pendingSettingsSubTab || undefined}
              onUnsavedChange={setUnsavedPlaces}
              saveTriggerRef={saveUnsavedTriggerRef}
            />
          )}
        </React.Suspense>

        {/* Global AI Root-Cause Analysis Modal, mounted only while open so its chunk loads on first use.
            It resets all its state on close, so unmounting it loses nothing. */}
        {aiSelectedLogs.length > 0 && (
          <React.Suspense fallback={null}>
            <AiAnalysisModal
              isOpen
              onClose={() => {
                setAiSelectedLogs([]);
                if (isMobile) {
                  setClearSelectionSignal((prev) => prev + 1);
                }
              }}
              selectedLogs={aiSelectedLogs}
              onNavigateToSettings={() => handleTabChange('settings')}
            />
          </React.Suspense>
        )}
      </main>

      {/* Unsaved Changes Confirmation Modal */}
      <UnsavedChangesModal
        isOpen={pendingTab !== null}
        onKeepEditing={() => finishPendingNavigation(null)}
        onDiscard={() => finishPendingNavigation(pendingTab)}
        onSave={async () => {
          const success = saveUnsavedTriggerRef.current ? await saveUnsavedTriggerRef.current() : true;
          // On a failed save (or a retention change that first needs its preview), stay on the page,
          // where the card shows what happened
          finishPendingNavigation(success ? pendingTab : null);
        }}
        message={`You have unsaved changes in ${activeTab === 'storage' ? 'Storage' : 'Settings'}: ${unsavedPlaces.join(' and ')}. Leaving now will discard those edits.`}
        discardLabel="Discard & Leave"
        zIndex="z-50"
      />
      </div>
    </MobileDockProvider>
    </AliasProvider>
    </QueryProvider>
  );
};

import React, { useCallback, useEffect, useMemo, useState, useRef } from 'react';
import {
  Settings,
  AlertCircle,
  RefreshCw,
  FileText,
  Globe,
  ArrowUpCircle,
  Server,
  Shield,
  Sliders,
  Palette,
} from 'lucide-react';
import { Key } from '../common/icons.ts';
import { Tabs, TabsLayout } from '../common/Tabs.tsx';
import { Card, CardHeader } from '../common/Card.tsx';
import { Checkbox, Field, SELECT_FIELD_CLASS, TextField } from '../common/Field.tsx';
import { EnvLock, lockedBy } from '../common/EnvLock.tsx';
import { useQueryClient } from '@tanstack/react-query';
import { SettingsSubTab, SystemSettings } from '../../types.ts';
import { SettingsResponseData } from '../../api/settings.ts';
import { fetchVersion } from '../../api/system.ts';
import { NotificationsCard } from './NotificationsCard.tsx';
import { HostAliasManager } from '../aliases/HostAliasManager.tsx';
import { AdvancedSettingsCard } from './AdvancedSettingsCard.tsx';
import { ApiTokensTab } from './ApiTokensTab.tsx';
import { DockerHostsTab } from './DockerHostsTab.tsx';
import { UnsavedChangesModal } from '../common/UnsavedChangesModal.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { useAiProviderConfig } from './useAiProviderConfig.ts';
import { AiProviderCard } from './AiProviderCard.tsx';
import { CardSaveFooter } from '../common/CardSaveFooter.tsx';
import { useCardSave } from './useCardSave.ts';
import {
  applySavedTheme,
  applyTheme,
  onSavedThemeChange,
  readThemeChoice,
  ThemeChoice,
  writeThemeChoice,
} from '../../utils/theme.ts';
import { useRefreshSettings, useSettingsQuery, useVersionQuery, VERSION_QUERY_KEY } from './settingsQuery.ts';
import { AboutCard } from './AboutCard.tsx';
import { ChangePasswordCard } from './ChangePasswordCard.tsx';
import { NetworkProxyCard } from './NetworkProxyCard.tsx';
import { SingleSignOnCard } from './SingleSignOnCard.tsx';
import { ConfigTransferCard } from './ConfigTransferCard.tsx';
import { useSavedForm } from './useSavedForm.ts';
import { isSettingsPath } from '../../utils/settingsPath.ts';
import { setShownPath } from '../../utils/shownPath.ts';


export const pathToSettingsSubTab = (pathname: string): SettingsSubTab => {
  const clean = pathname.replace(/\/+$/, '').toLowerCase();
  if (
    clean === '/sources' ||
    clean.startsWith('/sources/') ||
    clean === '/settings/sources' ||
    clean.startsWith('/settings/sources/') ||
    clean === '/aliases' ||
    clean.startsWith('/aliases/') ||
    clean === '/settings/aliases' ||
    clean.startsWith('/settings/aliases/')
  ) {
    return 'sources';
  }
  if (
    clean === '/settings/api-tokens' ||
    clean.startsWith('/settings/api-tokens/') ||
    clean === '/settings/tokens' ||
    clean.startsWith('/settings/tokens/')
  ) {
    return 'tokens';
  }
  if (clean === '/settings/security' || clean.startsWith('/settings/security/')) {
    return 'security';
  }
  if (clean === '/settings/advanced' || clean.startsWith('/settings/advanced/')) {
    return 'advanced';
  }
  return 'app';
};

export const settingsSubTabToPath = (subTab: SettingsSubTab): string => {
  switch (subTab) {
    case 'sources':
      return '/settings/sources';
    case 'tokens':
      return '/settings/api-tokens';
    case 'security':
      return '/settings/security';
    case 'advanced':
      return '/settings/advanced';
    case 'app':
    default:
      return '/settings/app';
  }
};

// The Application tab's cards and their fields (the AI provider has its own hook)
interface InstanceValues {
  app_url: string;
}
const INSTANCE_DEFAULTS: InstanceValues = { app_url: '' };
const instanceValues = (s: SettingsResponseData): InstanceValues => ({
  app_url: s.app_url ?? '',
});

interface LoggingValues {
  internal_log_level: string;
}
const LOGGING_DEFAULTS: LoggingValues = { internal_log_level: 'WARNING' };
const loggingValues = (s: SettingsResponseData): LoggingValues => ({
  internal_log_level: s.internal_log_level || 'WARNING',
});

interface DigestValues {
  daily_digest_enabled: boolean;
  daily_digest_channel_id: number | null;
  daily_digest_schedule_time: string;
}
const DIGEST_DEFAULTS: DigestValues = {
  daily_digest_enabled: false,
  daily_digest_channel_id: null,
  daily_digest_schedule_time: '09:00',
};
const digestValues = (s: SettingsResponseData): DigestValues => ({
  daily_digest_enabled: Boolean(s.daily_digest_enabled),
  daily_digest_channel_id: s.daily_digest_channel_id ?? null,
  daily_digest_schedule_time: s.daily_digest_schedule_time || '09:00',
});

interface UpdatesValues {
  check_for_updates: boolean;
}
const UPDATES_DEFAULTS: UpdatesValues = { check_for_updates: true };
const updatesValues = (s: SettingsResponseData): UpdatesValues => ({
  check_for_updates: s.check_for_updates ?? true,
});

const THEME_OPTIONS: SelectOption[] = [
  { value: 'dark', label: 'Dark' },
  { value: 'light', label: 'Light' },
  { value: 'system', label: 'Follow the device' },
];

interface ConsoleValues {
  show_severity_rewrite_markers: boolean;
}
const CONSOLE_DEFAULTS: ConsoleValues = { show_severity_rewrite_markers: true };
const consoleValues = (s: SettingsResponseData): ConsoleValues => ({
  show_severity_rewrite_markers: s.show_severity_rewrite_markers ?? true,
});

// Sub-tabs with a single child form (unmounted when another sub-tab is shown), with the prompt
// shown before switching away. Application and Security track multiple cards and name them instead.
const OWN_FORM_SUBTABS: Partial<Record<SettingsSubTab, string>> = {
  tokens: 'You have an unsaved change to the MCP setting.',
  advanced: 'You have unsaved changes in Advanced System Settings.',
};

// The card on each of those sub-tabs, as the leave prompt names it
const OWN_FORM_SUBTAB_CARDS: Partial<Record<SettingsSubTab, string>> = {
  tokens: 'API & MCP Access (MCP)',
  advanced: 'Advanced (Advanced System Settings)',
};

const INTERNAL_LOG_LEVEL_OPTIONS: SelectOption[] = [
  { value: 'WARNING', label: 'WARNING (Default - warnings & errors)' },
  { value: 'ERROR', label: 'ERROR (Errors & critical failures only)' },
  { value: 'CRITICAL', label: 'CRITICAL (Fatal system emergencies only)' },
  { value: 'INFO', label: 'INFO (All standard informational notices)' },
  { value: 'DEBUG', label: 'DEBUG (Detailed diagnostic traces)' },
  { value: 'DISABLED', label: 'DISABLED (Do not ingest internal logs)' },
];

export interface SettingsPanelProps {
  initialSubTab?: SettingsSubTab;
  onDirtyChange?: (isDirty: boolean) => void;
  /**
   * Where the unsaved edits are, one entry per sub-tab, such as "Application (AI Provider, Version
   * Updates)", so the app's leave prompt can name them.
   */
  onUnsavedChange?: (places: string[]) => void;
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
}

export const SettingsPanel: React.FC<SettingsPanelProps> = ({
  initialSubTab,
  onDirtyChange,
  onUnsavedChange,
  saveTriggerRef,
}) => {
  const queryClient = useQueryClient();
  const settingsQuery = useSettingsQuery();
  const settings = settingsQuery.data ?? null;
  const refreshSettings = useRefreshSettings();
  const versionInfo = useVersionQuery().data ?? null;
  const errorMsg = settingsQuery.isError
    ? settingsQuery.error.message || (settings ? 'Failed to refresh system settings.' : 'Failed to load system settings.')
    : null;

  // Sub-tab state
  const [activeSubTab, setActiveSubTab] = useState<SettingsSubTab>(() => {
    if (initialSubTab) return initialSubTab;
    return pathToSettingsSubTab(window.location.pathname);
  });

  // Unsaved edits on any Settings sub-tab are guarded before switching to another sub-tab:
  // Application edits live in this component (appDirtyRef), Security has two child cards
  // (ssoDirtyRef / proxyDirtyRef), and API & MCP / Advanced have one child form each (subTabDirtyRef).
  const [subTabDirty, setSubTabDirty] = useState<boolean>(false);
  const subTabDirtyRef = useRef<boolean>(false);
  const appDirtyRef = useRef<boolean>(false);
  const subTabSaveRef = useRef<(() => Promise<boolean>) | null>(null);
  const [ssoDirty, setSsoDirty] = useState<boolean>(false);
  const [proxyDirty, setProxyDirty] = useState<boolean>(false);
  const ssoDirtyRef = useRef<boolean>(false);
  const proxyDirtyRef = useRef<boolean>(false);
  const ssoSaveRef = useRef<(() => Promise<boolean>) | null>(null);
  const proxySaveRef = useRef<(() => Promise<boolean>) | null>(null);
  const [pendingSubTab, setPendingSubTab] = useState<SettingsSubTab | null>(null);
  const pendingSubTabRef = useRef<SettingsSubTab | null>(pendingSubTab);
  pendingSubTabRef.current = pendingSubTab;
  const activeSubTabRef = useRef<SettingsSubTab>(activeSubTab);
  activeSubTabRef.current = activeSubTab;

  const isCurrentSubTabDirty = useCallback(
    () => {
      const tab = activeSubTabRef.current;
      if (tab === 'app') return appDirtyRef.current;
      if (tab === 'security') return ssoDirtyRef.current || proxyDirtyRef.current;
      return OWN_FORM_SUBTABS[tab] !== undefined && subTabDirtyRef.current;
    },
    [],
  );

  const clearChildDirtyFlags = useCallback(() => {
    subTabDirtyRef.current = false;
    setSubTabDirty(false);
    ssoDirtyRef.current = false;
    setSsoDirty(false);
    proxyDirtyRef.current = false;
    setProxyDirty(false);
  }, []);

  const commitSubTabChange = (nextSubTab: SettingsSubTab) => {
    setActiveSubTab(nextSubTab);
    if (nextSubTab !== activeSubTabRef.current) {
      clearChildDirtyFlags();
    }
    const targetPath = settingsSubTabToPath(nextSubTab);
    if (window.location.pathname !== targetPath) {
      window.history.pushState(null, '', targetPath);
    }
  };

  const handleSubTabChange = (nextSubTab: SettingsSubTab) => {
    if (nextSubTab !== activeSubTab && isCurrentSubTabDirty()) {
      setPendingSubTab(nextSubTab);
      return;
    }
    commitSubTabChange(nextSubTab);
  };

  const handleSubTabDirtyChange = useCallback((dirty: boolean) => {
    subTabDirtyRef.current = dirty;
    setSubTabDirty(dirty);
  }, []);

  const handleSsoDirtyChange = useCallback((dirty: boolean) => {
    ssoDirtyRef.current = dirty;
    setSsoDirty(dirty);
  }, []);

  const handleProxyDirtyChange = useCallback((dirty: boolean) => {
    proxyDirtyRef.current = dirty;
    setProxyDirty(dirty);
  }, []);

  // The AI provider form is compared with the settings it was last filled from, and follows newer
  // saved settings (a save on another card, or Settings opened again) only while it has no edits.
  const [aiBaseline, setAiBaseline] = useState<SettingsResponseData | null>(null);
  const ai = useAiProviderConfig(aiBaseline);
  if (settings && settings !== aiBaseline && !ai.isDirty) {
    setAiBaseline(settings);
    ai.applySettings(settings);
  }
  const fillAiForm = (s: SettingsResponseData) => {
    setAiBaseline(s);
    ai.applySettings(s);
  };

  // Each of the Application tab's other cards has its own fields, sent by its own Save
  const savedInstance = useMemo(() => (settings ? instanceValues(settings) : null), [settings]);
  const instanceForm = useSavedForm<InstanceValues>(savedInstance, INSTANCE_DEFAULTS, {
    app_url: (v) => v.trim(),
  });
  const savedLogging = useMemo(() => (settings ? loggingValues(settings) : null), [settings]);
  const loggingForm = useSavedForm<LoggingValues>(savedLogging, LOGGING_DEFAULTS);
  const savedDigest = useMemo(() => (settings ? digestValues(settings) : null), [settings]);
  const digestForm = useSavedForm<DigestValues>(savedDigest, DIGEST_DEFAULTS, {
    daily_digest_schedule_time: (v) => v.trim(),
  });
  const savedUpdates = useMemo(() => (settings ? updatesValues(settings) : null), [settings]);
  const updatesForm = useSavedForm<UpdatesValues>(savedUpdates, UPDATES_DEFAULTS);
  const savedConsole = useMemo(() => (settings ? consoleValues(settings) : null), [settings]);
  const consoleForm = useSavedForm<ConsoleValues>(savedConsole, CONSOLE_DEFAULTS);
  // The theme is kept by this browser, not the server: a pick shows at once, Save stores it, and
  // Discard (or leaving Settings) puts the saved one back
  const [savedTheme, setSavedTheme] = useState<ThemeChoice>(readThemeChoice);
  const [themeChoice, setThemeChoice] = useState<ThemeChoice>(savedTheme);
  const themeDirty = themeChoice !== savedTheme;
  const appearanceDirty = consoleForm.isDirty || themeDirty;
  useEffect(() => applySavedTheme, []);
  // Another tab saved a theme: it becomes the saved one here, and replaces the choice unless it is a preview
  useEffect(
    () =>
      onSavedThemeChange((saved, previous) => {
        setSavedTheme(saved);
        setThemeChoice((choice) => (choice === previous ? saved : choice));
      }),
    [],
  );
  const appUrl = instanceForm.values.app_url;
  const internalLogLevel = loggingForm.values.internal_log_level;
  const {
    daily_digest_enabled: digestEnabled,
    daily_digest_channel_id: digestChannelId,
    daily_digest_schedule_time: digestScheduleTime,
  } = digestForm.values;
  const checkForUpdates = updatesForm.values.check_for_updates;
  const showSeverityRewriteMarkers = consoleForm.values.show_severity_rewrite_markers;
  const serverTimezone = settings?.server_timezone || undefined;

  const instanceSave = useCardSave('Failed to update settings.');
  const loggingSave = useCardSave('Failed to update settings.');
  const aiSave = useCardSave('Failed to update settings.');
  const digestSave = useCardSave('Failed to update settings.');
  const appearanceSave = useCardSave('Failed to update settings.');
  const updatesSave = useCardSave('Failed to update settings.');

  const isDirty = Boolean(
    settings &&
      (instanceForm.isDirty || loggingForm.isDirty || ai.isDirty || digestForm.isDirty || appearanceDirty || updatesForm.isDirty)
  );
  appDirtyRef.current = isDirty;

  // The model list for the saved provider, once the settings have loaded
  const settingsLoaded = settings !== null;
  useEffect(() => {
    if (settings?.ai_enabled) ai.loadModels(settings.ai_provider);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the settings first load; later saves reload the list themselves
  }, [settingsLoaded]);

  // For the cards and tabs that save settings themselves (notification targets, MCP, Advanced, import)
  const reloadSettings = async () => {
    await refreshSettings();
  };

  // A card's Save reports a failed reload rather than "Saved" over its old values
  const reloadAfterSave = () => refreshSettings({ throwOnError: true });
  const reloadAfterCardSave = async () => {
    await reloadAfterSave();
  };

  const saveInstance = () => instanceSave.save(instanceForm.changes(), { onSaved: reloadAfterSave });

  const saveLogging = () => loggingSave.save(loggingForm.changes(), { onSaved: reloadAfterSave });

  const saveAi = () =>
    aiSave.save(ai.buildChangedPayload() as Partial<SystemSettings>, {
      onSaved: async () => {
        const fresh = await reloadAfterSave();
        if (!fresh) return;
        fillAiForm(fresh);
        // The model list for the provider and key just saved
        if (fresh.ai_enabled) ai.loadModels(fresh.ai_provider);
      },
      noticeFor: (res) =>
        res?.ai_api_key_cleared
          ? 'API key cleared because the endpoint changed. Enter the key again if the new endpoint needs one.'
          : null,
    });

  const saveDigest = () => {
    const changes = digestForm.changes();
    const timeValid = /^([01]\d|2[0-3]):([0-5]\d)$/.test(digestScheduleTime.trim());
    // Turning the digest off with a cleared draft time leaves the saved time alone
    if (!digestEnabled && !timeValid) {
      delete changes.daily_digest_schedule_time;
    }
    return digestSave.save(changes, {
      validate: () =>
        digestEnabled && !timeValid
          ? 'Choose a schedule time for the daily digest.'
          : null,
      onSaved: reloadAfterSave,
    });
  };

  const saveAppearance = () => {
    if (themeDirty) {
      writeThemeChoice(themeChoice);
      setSavedTheme(themeChoice);
    }
    return appearanceSave.save(consoleForm.changes(), { onSaved: reloadAfterSave, savedInBrowser: themeDirty ? 'The theme is saved in this browser.' : null,
    });
  };

  const pickTheme = (choice: ThemeChoice) => {
    setThemeChoice(choice);
    applyTheme(choice);
  };

  const saveUpdates = () =>
    updatesSave.save(updatesForm.changes(), {
      onSaved: async () => {
        await reloadAfterSave();
        // The About card's latest release follows the new setting
        queryClient
          .fetchQuery({ queryKey: VERSION_QUERY_KEY, queryFn: () => fetchVersion(true), staleTime: 0 })
          .catch(() => {});
      },
    });

  // Emptying the key field is a pending change like any other edit: it is sent as an empty
  // key by the AI Provider card's Save, so leaving the field never saves (or discards) anything by itself.
  const handleApiKeyEnter = async () => {
    await saveAi();
  };

  const discardInstance = () => {
    instanceForm.reset();
    instanceSave.clear();
  };

  const discardLogging = () => {
    loggingForm.reset();
    loggingSave.clear();
  };

  const discardAi = () => {
    aiSave.clear();
    if (!settings) return;
    const shownProvider = ai.aiProvider;
    fillAiForm(settings);
    ai.resetModelPickers();
    if (settings.ai_enabled && shownProvider !== settings.ai_provider) {
      ai.loadModels(settings.ai_provider);
    }
  };

  const discardDigest = () => {
    digestForm.reset();
    digestSave.clear();
  };

  const discardAppearance = () => {
    consoleForm.reset();
    appearanceSave.clear();
    setThemeChoice(savedTheme);
    applyTheme(savedTheme);
  };

  const discardUpdates = () => {
    updatesForm.reset();
    updatesSave.clear();
  };

  const discardAppCards = () => {
    if (instanceForm.isDirty) discardInstance();
    if (loggingForm.isDirty) discardLogging();
    if (ai.isDirty) discardAi();
    if (digestForm.isDirty) discardDigest();
    if (appearanceDirty) discardAppearance();
    if (updatesForm.isDirty) discardUpdates();
  };

  // The unsaved changes guard in App.tsx puts this address back when it holds a navigation back
  useEffect(() => {
    setShownPath(settingsSubTabToPath(activeSubTab));
    return () => setShownPath(null);
  }, [activeSubTab]);

  useEffect(() => {
    if (initialSubTab) {
      setActiveSubTab(initialSubTab);
      const target = settingsSubTabToPath(initialSubTab);
      if (window.location.pathname !== target) {
        window.history.pushState(null, '', target);
      }
    }
  }, [initialSubTab]);

  useEffect(() => {
    const handlePopState = () => {
      if (!isSettingsPath(window.location.pathname)) {
        // Another page: the unsaved changes guard in App.tsx asks and keeps its full address. A
        // question still open here about another sub-tab gives way to that one.
        setPendingSubTab(null);
        return;
      }
      const nextSubTab = pathToSettingsSubTab(window.location.pathname);
      const shown = activeSubTabRef.current;
      if (nextSubTab !== shown && isCurrentSubTabDirty()) {
        // Stay on the shown tab and ask first, like a click on another sub-tab would.
        window.history.pushState(null, '', settingsSubTabToPath(shown));
        setPendingSubTab(nextSubTab);
        return;
      }
      setActiveSubTab(nextSubTab);
      if (nextSubTab !== shown) {
        clearChildDirtyFlags();
      }
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [isCurrentSubTabDirty, clearChildDirtyFlags]);

  useEffect(() => {
    const clean = window.location.pathname.replace(/\/+$/, '').toLowerCase();
    if (clean === '/aliases' || clean === '/settings/aliases') {
      window.history.replaceState(null, '', '/settings/sources');
    }
  }, []);

  // Notify the parent of unsaved edits on the shown sub-tab (switching sub-tabs with unsaved
  // edits asks first, so only the shown sub-tab can have them).
  const securityDirty = ssoDirty || proxyDirty;
  const hasUnsavedChanges =
    activeSubTab === 'app'
      ? isDirty
      : activeSubTab === 'security'
        ? securityDirty
        : OWN_FORM_SUBTABS[activeSubTab] !== undefined && subTabDirty;
  useEffect(() => {
    onDirtyChange?.(hasUnsavedChanges);
  }, [hasUnsavedChanges, onDirtyChange]);

  // The same edits by card, for the leave prompt's message
  const unsavedAppCards = settings
    ? [
        instanceForm.isDirty && 'Public Instance URL',
        loggingForm.isDirty && 'Internal Application Logging',
        ai.isDirty && 'AI Provider',
        digestForm.isDirty && 'Daily Digest',
        appearanceDirty && 'Appearance',
        updatesForm.isDirty && 'Version Updates',
      ].filter(Boolean)
    : [];
  const unsavedSecurityCards = [
    ssoDirty && 'Single Sign-On',
    proxyDirty && 'Network & Reverse Proxy',
  ].filter(Boolean);
  const unsavedPlaces = (
    activeSubTab === 'app'
      ? unsavedAppCards.length
        ? [`Application (${unsavedAppCards.join(', ')})`]
        : []
      : activeSubTab === 'security'
        ? unsavedSecurityCards.length
          ? [`Security (${unsavedSecurityCards.join(', ')})`]
          : []
        : subTabDirty && OWN_FORM_SUBTAB_CARDS[activeSubTab]
          ? [OWN_FORM_SUBTAB_CARDS[activeSubTab]]
          : []
  ).join('\n');
  useEffect(() => {
    onUnsavedChange?.(unsavedPlaces ? unsavedPlaces.split('\n') : []);
  }, [unsavedPlaces, onUnsavedChange]);

  const subTabLeaveMessage =
    activeSubTab === 'app'
      ? unsavedAppCards.length
        ? `You have unsaved changes in Application (${unsavedAppCards.join(', ')}).`
        : 'You have unsaved changes in Application.'
      : activeSubTab === 'security'
        ? unsavedSecurityCards.length
          ? `You have unsaved changes in Security (${unsavedSecurityCards.join(', ')}).`
          : 'You have unsaved changes in Security.'
        : (OWN_FORM_SUBTABS[activeSubTab] ?? '');

  // Warn on page unload/refresh when unsaved changes exist
  useEffect(() => {
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      if (hasUnsavedChanges) {
        e.preventDefault();
        e.returnValue = '';
        return '';
      }
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [hasUnsavedChanges]);

  // A card whose save from a leave question failed: brought into view once shown,
  // since the question closes and the error is at that card
  const [revealCard, setRevealCard] = useState<string | null>(null);
  useEffect(() => {
    if (!revealCard || (activeSubTab !== 'app' && activeSubTab !== 'security')) return;
    const footer = Array.from(document.querySelectorAll<HTMLElement>('[data-card-save]')).find(
      (el) => el.dataset.cardSave === revealCard,
    );
    footer?.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
    setRevealCard(null);
  }, [revealCard, activeSubTab]);

  // Saves every card with unsaved edits on the shown sub-tab. Resolves false as soon as one save
  // fails, so the caller does not leave the tab and a failed card is scrolled into view.
  const saveAllChanges = async (): Promise<boolean> => {
    if (activeSubTabRef.current === 'security') {
      const securityCards: [boolean, (() => Promise<boolean>) | null, string][] = [
        [ssoDirtyRef.current, ssoSaveRef.current, 'Single Sign-On'],
        [proxyDirtyRef.current, proxySaveRef.current, 'Network & Reverse Proxy'],
      ];
      for (const [dirty, save, cardName] of securityCards) {
        if (dirty && save && !(await save())) {
          setRevealCard(cardName);
          return false;
        }
      }
      return true;
    }
    if (activeSubTabRef.current !== 'app') {
      return subTabDirtyRef.current && subTabSaveRef.current ? subTabSaveRef.current() : true;
    }
    if (settings) {
      const appCards: [boolean, () => Promise<boolean>, string][] = [
        [instanceForm.isDirty, saveInstance, 'Public Instance URL'],
        [loggingForm.isDirty, saveLogging, 'Internal Application Logging'],
        [ai.isDirty, saveAi, 'AI Provider'],
        [digestForm.isDirty, saveDigest, 'Daily Digest'],
        [appearanceDirty, saveAppearance, 'Appearance'],
        [updatesForm.isDirty, saveUpdates, 'Version Updates'],
      ];
      for (const [dirty, save, cardName] of appCards) {
        if (dirty && !(await save())) {
          setRevealCard(cardName);
          return false;
        }
      }
    }
    return true;
  };

  // Expose programmatic save function for navigation guards (Save & Continue).
  useEffect(() => {
    if (saveTriggerRef) {
      saveTriggerRef.current = saveAllChanges;
    }
    return () => {
      if (saveTriggerRef) {
        saveTriggerRef.current = null;
      }
    };
  });

  if (settingsQuery.isPending) {
    return (
      <div className="p-8 text-center text-fg-muted font-mono text-xs flex items-center justify-center gap-2">
        <RefreshCw className="w-4 h-4 animate-spin text-accent-500" />
        <span>Loading system settings...</span>
      </div>
    );
  }

  const settingsTabs = [
    { id: 'app' as const, label: 'Application', shortLabel: 'App', icon: <Settings /> },
    { id: 'sources' as const, label: 'Sources', icon: <Server /> },
    { id: 'tokens' as const, label: 'API & MCP Access', shortLabel: 'API & MCP', icon: <Key /> },
    { id: 'security' as const, label: 'Security', icon: <Shield /> },
    { id: 'advanced' as const, label: 'Advanced', icon: <Sliders /> },
  ];
  const activeTabItem = settingsTabs.find((item) => item.id === activeSubTab) ?? settingsTabs[0];

  return (
    <div className="max-w-5xl xl:max-w-7xl mx-auto p-3 sm:p-6 space-y-6 sm:space-y-8">
      <TabsLayout
        icon={<Settings />}
        breadcrumbParent="Settings"
        activeLabel={activeTabItem.label}
        title={
          <div>
            <h2 className="text-base font-bold text-fg-strong flex items-center gap-2">
              <Settings className="w-5 h-5 text-accent-500" />
              <span>Settings</span>
            </h2>
          </div>
        }
        notice={
          errorMsg && (
            <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
              <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
              <span>{errorMsg}</span>
            </div>
          )
        }
        nav={
          <Tabs
            label="Settings sections"
            active={activeSubTab}
            onSelect={handleSubTabChange}
            items={settingsTabs}
          />
        }
      >
        {/* Sub-tab 1: Application */}
        {activeSubTab === 'app' && (
          <div className="space-y-6">
            {/* Each card is a form of its own, saved by the Save at its foot */}
            <form onSubmit={(e) => { e.preventDefault(); void saveInstance(); }}>
              <Card>
                <CardHeader
                  icon={<Globe />}
                  title="Public Instance URL"
                />

                <TextField
                  label="Public Instance URL"
                  help="Used for Single Sign-On redirect URIs, alert notification links and MCP URLs. Must be a root http:// or https:// URL with no sub-path."
                  id="app-url"
                  type="text"
                  placeholder="https://logs.example.com"
                  value={appUrl}
                  onChange={(e) => instanceForm.set('app_url', e.target.value)}
                  disabled={Boolean(lockedBy(settings, 'app_url'))}
                  hint={lockedBy(settings, 'app_url') && <EnvLock envVar={lockedBy(settings, 'app_url')} />}
                  mono
                />

                <CardSaveFooter
                  cardName="Public Instance URL"
                  isDirty={instanceForm.isDirty}
                  state={instanceSave}
                  onDiscard={discardInstance}
                />
              </Card>
            </form>

            <form onSubmit={(e) => { e.preventDefault(); void saveLogging(); }}>
              <Card>
                <CardHeader
                  icon={<FileText />}
                  title="Internal Application Logging"
                  help="LogShed's own logs, stored under the source logshed like any other."
                  actions={
                    <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-sm bg-canvas border border-line-subtle text-[11px] font-mono text-fg-muted">
                      <span>Source: <code className="text-accent-400">logshed</code></span>
                    </div>
                  }
                />

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <Field
                    label="Internal Log Severity Threshold"
                    id="internal-log-level"
                    hint={lockedBy(settings, 'internal_log_level') && <EnvLock envVar={lockedBy(settings, 'internal_log_level')} />}
                    help="Logs at or above this level are captured into LogShed. Logs from alerting, notifications and AI analysis are stored but never trigger alert rules, so a rule cannot fire itself. Ingestion pipeline and live stream logs are not captured."
                  >
                    {({ id, labelId, 'aria-describedby': describedBy }) => (
                      <SelectDropdown
                        variant="panel"
                        fieldClassName={SELECT_FIELD_CLASS}
                        id={id}
                        labelledBy={labelId}
                        describedBy={describedBy}
                        label="Internal Log Severity Threshold"
                        options={INTERNAL_LOG_LEVEL_OPTIONS}
                        value={internalLogLevel}
                        disabled={Boolean(lockedBy(settings, 'internal_log_level'))}
                        onChange={(v) => loggingForm.set('internal_log_level', v)}
                      />
                    )}
                  </Field>
                </div>

                <CardSaveFooter
                  cardName="Internal Application Logging"
                  isDirty={loggingForm.isDirty}
                  state={loggingSave}
                  onDiscard={discardLogging}
                />
              </Card>
            </form>

            <form onSubmit={(e) => { e.preventDefault(); void saveAi(); }}>
              <AiProviderCard
                ai={ai}
                onApiKeyEnter={handleApiKeyEnter}
                serverTimezone={serverTimezone}
                footer={<CardSaveFooter cardName="AI Provider" isDirty={ai.isDirty} state={aiSave} onDiscard={discardAi} />}
              />
            </form>

            {/* Notification targets save through their dialog; the Daily Digest card below them has its own Save */}
            <NotificationsCard
              settings={settings}
              onSettingsSaved={reloadSettings}
              digestEnabled={digestEnabled}
              onDigestEnabledChange={(v) => digestForm.set('daily_digest_enabled', v)}
              digestChannelId={digestChannelId}
              onDigestChannelIdChange={(v) => digestForm.set('daily_digest_channel_id', v)}
              digestScheduleTime={digestScheduleTime}
              onDigestScheduleTimeChange={(v) => digestForm.set('daily_digest_schedule_time', v)}
              isSavingSettings={digestSave.isSaving}
              onDigestSubmit={saveDigest}
              digestFooter={
                <CardSaveFooter cardName="Daily Digest" isDirty={digestForm.isDirty} state={digestSave} onDiscard={discardDigest} />
              }
            />

            <form onSubmit={(e) => { e.preventDefault(); void saveAppearance(); }}>
              <Card>
                <CardHeader
                  icon={<Palette />}
                  title="Appearance"
                />

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <Field
                    label="Theme"
                    id="theme-choice"
                    help="Kept by this browser only. Follow the device switches between light and dark with your system setting."
                  >
                    {({ id, labelId }) => (
                      <SelectDropdown
                        variant="panel"
                        fieldClassName={SELECT_FIELD_CLASS}
                        id={id}
                        labelledBy={labelId}
                        label="Theme"
                        options={THEME_OPTIONS}
                        value={themeChoice}
                        onChange={(v) => pickTheme(v as ThemeChoice)}
                      />
                    )}
                  </Field>
                </div>

                <div>
                  <Checkbox
                    label="Mark logs whose severity was rewritten by a rule"
                    help="Shows a corner marker on the severity badge of rows changed by a severity rule. The log drawer always shows the original severity."
                    checked={showSeverityRewriteMarkers}
                    onChange={(e) => consoleForm.set('show_severity_rewrite_markers', e.target.checked)}
                  />
                </div>

                <CardSaveFooter
                  cardName="Appearance"
                  isDirty={appearanceDirty}
                  state={appearanceSave}
                  onDiscard={discardAppearance}
                />
              </Card>
            </form>

            <form onSubmit={(e) => { e.preventDefault(); void saveUpdates(); }}>
              <Card>
                <CardHeader
                  icon={<ArrowUpCircle />}
                  title="Version Updates"
                  help="LogShed checks GitHub Container Registry for new stable releases and shows a badge in the header when one is out. When this is off, it contacts no registry and shows no badge."
                />

                <div>
                  <Checkbox
                    label="Check for new versions"
                    checked={checkForUpdates}
                    onChange={(e) => updatesForm.set('check_for_updates', e.target.checked)}
                  />
                </div>

                <CardSaveFooter
                  cardName="Version Updates"
                  isDirty={updatesForm.isDirty}
                  state={updatesSave}
                  onDiscard={discardUpdates}
                />
              </Card>
            </form>

            {/* About LogShed Section */}
            <AboutCard versionInfo={versionInfo} checkForUpdates={checkForUpdates} />
          </div>
        )}

        {/* Sub-tab 2: Sources (Host Aliases + Docker Hosts) */}
        {activeSubTab === 'sources' && (
          <div className="space-y-6">
            <HostAliasManager />
            <DockerHostsTab />
          </div>
        )}

        {/* Sub-tab 3: API & MCP Access */}
        {activeSubTab === 'tokens' && (
          <ApiTokensTab
            settings={settings}
            onSettingsSaved={reloadAfterCardSave}
            onDirtyChange={handleSubTabDirtyChange}
            saveTriggerRef={subTabSaveRef}
          />
        )}

        {/* Sub-tab 4: Security */}
        {activeSubTab === 'security' && (
          <div className="space-y-6">
            <SingleSignOnCard
              settings={settings}
              onSettingsSaved={reloadAfterCardSave}
              onDirtyChange={handleSsoDirtyChange}
              saveTriggerRef={ssoSaveRef}
            />
            <NetworkProxyCard
              settings={settings}
              onSettingsSaved={reloadAfterCardSave}
              onDirtyChange={handleProxyDirtyChange}
              saveTriggerRef={proxySaveRef}
            />
            <ChangePasswordCard />
          </div>
        )}

        {/* Sub-tab 5: Advanced */}
        {activeSubTab === 'advanced' && (
          <div className="space-y-6">
            {/* Advanced System Settings */}
            <AdvancedSettingsCard
              settings={settings}
              onSettingsSaved={reloadAfterCardSave}
              onDirtyChange={handleSubTabDirtyChange}
              saveTriggerRef={subTabSaveRef}
            />

            {/* The whole configuration to a file and back */}
            <ConfigTransferCard serverTimezone={serverTimezone} onImported={reloadSettings} />
          </div>
        )}
      </TabsLayout>

      {/* Unsaved edits on the shown sub-tab: asked before another sub-tab replaces it */}
      <UnsavedChangesModal
        isOpen={pendingSubTab !== null}
        onKeepEditing={() => setPendingSubTab(null)}
        onDiscard={() => {
          const target = pendingSubTab;
          setPendingSubTab(null);
          if (activeSubTab === 'app') discardAppCards();
          if (target) commitSubTabChange(target);
        }}
        onSave={async () => {
          const saved = await saveAllChanges();
          // On a failed save, close and stay on the tab, where the card shows what happened (as the
          // question on leaving Settings does). The question may have been closed during the save: read
          // now, so that a closed one no longer changes the sub-tab or the address.
          const target = pendingSubTabRef.current;
          setPendingSubTab(null);
          if (saved && target) commitSubTabChange(target);
        }}
        message={subTabLeaveMessage}
        discardLabel="Discard & Leave"
        zIndex="z-50"
      />
    </div>
  );
};

export default SettingsPanel;

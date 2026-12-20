import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Database,
  AlertCircle,
  ChartColumn,
  RefreshCw,
} from 'lucide-react';
import { StorageMetricsResponse } from '../../types.ts';
import { fetchSettings, updateSettings } from '../../api/settings.ts';
import { fetchStorageMetrics } from '../../api/system.ts';
import { StorageCard } from './StorageCard.tsx';
import { RetentionSlider } from './RetentionSlider.tsx';
import { StorageTrendChart } from './StorageTrendChart.tsx';
import { DeleteLogsCard } from './DeleteLogsCard.tsx';
import { DatabaseBackupsCard } from './DatabaseBackupsCard.tsx';
import { LogFilesCard } from './LogFilesCard.tsx';
import { StorageInsights } from './StorageInsights.tsx';
import { Tabs, TabsLayout } from '../common/Tabs.tsx';
import { UnsavedChangesModal } from '../common/UnsavedChangesModal.tsx';
import { setShownPath } from '../../utils/shownPath.ts';
import { lockedBy } from '../common/EnvLock.tsx';

export type StorageSubTab = 'overview' | 'insights';

export const pathToStorageSubTab = (pathname: string): StorageSubTab =>
  pathname.replace(/\/+$/, '').toLowerCase() === '/storage/insights' ? 'insights' : 'overview';

export const storageSubTabToPath = (subTab: StorageSubTab): string =>
  subTab === 'insights' ? '/storage/insights' : '/storage';

export interface StoragePanelProps {
  /** The cards with unsaved edits (only Log Retention Policy has a form), for the app's leave prompt. */
  onUnsavedChange?: (cards: string[]) => void;
  /** Set to the save of those edits, for the leave prompt's Save. */
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
}

export const StoragePanel: React.FC<StoragePanelProps> = ({ onUnsavedChange, saveTriggerRef }) => {
  // The slider's own save, for this page's sub-tab question when the app gives none
  const ownSaveRef = useRef<(() => Promise<boolean>) | null>(null);
  const saveRef = saveTriggerRef ?? ownSaveRef;
  const retentionDirtyRef = useRef(false);
  const handleRetentionDirty = useCallback(
    (dirty: boolean) => {
      retentionDirtyRef.current = dirty;
      onUnsavedChange?.(dirty ? ['Log Retention Policy'] : []);
    },
    [onUnsavedChange]
  );
  // Discard puts a new slider in place, which starts from the saved retention
  const [sliderKey, setSliderKey] = useState(0);
  const [storageMetrics, setStorageMetrics] = useState<StorageMetricsResponse | null>(null);
  const [retentionDays, setRetentionDays] = useState<number>(14);
  const [maxRetentionDays, setMaxRetentionDays] = useState<number | undefined>(30);
  const [retentionLockedBy, setRetentionLockedBy] = useState<string | undefined>(undefined);
  const [backupBeforeMigration, setBackupBeforeMigration] = useState<boolean>(true);
  const [backupLockedBy, setBackupLockedBy] = useState<string | undefined>(undefined);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [subTab, setSubTab] = useState<StorageSubTab>(() => pathToStorageSubTab(window.location.pathname));
  const subTabRef = useRef(subTab);
  subTabRef.current = subTab;
  // The sub-tab asked for while the slider has an unsaved move: shown once the move is saved or discarded
  const [pendingSubTab, setPendingSubTab] = useState<StorageSubTab | null>(null);

  // Back and Forward move between the sub-tabs as they move between pages
  useEffect(() => {
    // A path outside Storage is the page being left (or held back by the unsaved changes guard,
    // which puts the shown sub-tab's path back): the sub-tab stays as it is
    const onPopState = () => {
      if (!window.location.pathname.startsWith('/storage')) return;
      const next = pathToStorageSubTab(window.location.pathname);
      if (next !== subTabRef.current && retentionDirtyRef.current) {
        // Stay on the shown sub-tab and ask first, as a click on the other sub-tab does
        window.history.pushState(null, '', storageSubTabToPath(subTabRef.current));
        setPendingSubTab(next);
        return;
      }
      setSubTab(next);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  useEffect(() => {
    setShownPath(storageSubTabToPath(subTab));
    return () => setShownPath(null);
  }, [subTab]);

  const showSubTab = (next: StorageSubTab) => {
    const path = storageSubTabToPath(next);
    if (window.location.pathname !== path) window.history.pushState(null, '', path);
    setSubTab(next);
  };

  // An unsaved slider move asks before the other sub-tab replaces it, as Settings' sub-tabs do
  const selectSubTab = (next: StorageSubTab) => {
    if (next !== subTab && retentionDirtyRef.current) {
      setPendingSubTab(next);
      return;
    }
    showSubTab(next);
  };

  const loadAllData = async () => {
    try {
      setIsLoading(true);
      setErrorMsg(null);

      const [settRes, storRes] = await Promise.all([
        fetchSettings(true),
        fetchStorageMetrics(),
      ]);

      setRetentionDays(settRes.retention_days);
      setMaxRetentionDays(settRes.max_retention_days);
      setRetentionLockedBy(lockedBy(settRes, 'retention_days'));
      setBackupBeforeMigration(settRes.backup_before_migration ?? true);
      setBackupLockedBy(lockedBy(settRes, 'backup_before_migration'));
      setStorageMetrics(storRes);
    } catch (err: any) {
      setErrorMsg(err.message || 'Failed to load storage and retention data.');
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    loadAllData();
  }, []);

  const reloadStorageMetrics = async () => {
    try {
      setStorageMetrics(await fetchStorageMetrics());
    } catch {
      // The figures refresh on the next visit
    }
  };

  const handleSaveBackupBeforeMigration = async (value: boolean) => {
    await updateSettings({ backup_before_migration: value });
    setBackupBeforeMigration(value);
  };

  const handleSaveRetention = async (newDays: number) => {
    await updateSettings({ retention_days: newDays });
    setRetentionDays(newDays);
  };

  if (isLoading && !storageMetrics) {
    return (
      <div className="p-8 text-center text-fg-muted font-mono text-xs flex items-center justify-center gap-2">
        <RefreshCw className="w-4 h-4 animate-spin text-accent-500" />
        <span>Loading storage metrics and retention configuration...</span>
      </div>
    );
  }

  const storageTabs = [
    { id: 'overview' as const, label: 'Overview', icon: <Database /> },
    { id: 'insights' as const, label: 'Insights', icon: <ChartColumn /> },
  ];
  const activeTabItem = storageTabs.find((item) => item.id === subTab) ?? storageTabs[0];

  return (
    <div className="max-w-5xl xl:max-w-7xl mx-auto p-3 sm:p-6 space-y-6 sm:space-y-8">
      <TabsLayout
        icon={<Database />}
        breadcrumbParent="Storage"
        activeLabel={activeTabItem.label}
        title={
          <div>
            <h2 className="text-base font-bold text-fg-strong flex items-center gap-2">
              <Database className="w-5 h-5 text-accent-500" />
              <span>Storage</span>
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
            label="Storage sections"
            active={subTab}
            onSelect={selectSubTab}
            items={storageTabs}
          />
        }
      >
        {/* Kept while Insights is shown, so coming back does not load it again */}
        <section className="space-y-4" hidden={subTab !== 'overview'}>
          <StorageCard metrics={storageMetrics} />
          {retentionDays !== undefined && (
            <RetentionSlider
              key={sliderKey}
              retentionDays={retentionDays}
              maxRetentionDays={maxRetentionDays}
              retentionLockedBy={retentionLockedBy}
              onSaveRetention={handleSaveRetention}
              onPruneCompleted={loadAllData}
              onDirtyChange={handleRetentionDirty}
              saveTriggerRef={saveRef}
              logFiles={storageMetrics?.log_files}
              diskFreeBytes={storageMetrics?.disk_free_bytes}
            />
          )}

          <DatabaseBackupsCard
            backupBeforeMigration={backupBeforeMigration}
            backupBeforeMigrationLockedBy={backupLockedBy}
            onSaveBackupBeforeMigration={handleSaveBackupBeforeMigration}
            onBackupsChanged={reloadStorageMetrics}
          />

          <StorageTrendChart history={storageMetrics?.history || []} />

          {/* Reference more than a control, so it sits low on the page, beside deleting logs */}
          <LogFilesCard files={storageMetrics?.log_files ?? []} retentionDays={storageMetrics?.retention_days} />

          <DeleteLogsCard onLogsDeleted={loadAllData} />
        </section>

        {subTab === 'insights' && <StorageInsights />}
      </TabsLayout>

      <UnsavedChangesModal
        isOpen={pendingSubTab !== null}
        onKeepEditing={() => setPendingSubTab(null)}
        onDiscard={() => {
          const target = pendingSubTab;
          setPendingSubTab(null);
          setSliderKey((k) => k + 1);
          if (target) showSubTab(target);
        }}
        onSave={async () => {
          const saved = saveRef.current ? await saveRef.current() : true;
          // A failed save, or a lower retention's preview of what it deletes, stays on Overview
          const target = pendingSubTab;
          setPendingSubTab(null);
          if (saved && target) showSubTab(target);
        }}
        message="You have unsaved changes in Log Retention Policy."
        discardLabel="Discard & Leave"
        zIndex="z-50"
      />
    </div>
  );
};

export default StoragePanel;

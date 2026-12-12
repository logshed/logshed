import React, { useCallback, useEffect, useState } from 'react';
import {
  Database,
  AlertCircle,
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
import { TopSourcesCard } from './TopSourcesCard.tsx';

export interface StoragePanelProps {
  /** The cards with unsaved edits (only Log Retention Policy has a form), for the app's leave prompt. */
  onUnsavedChange?: (cards: string[]) => void;
  /** Set to the save of those edits, for the leave prompt's Save. */
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
}

export const StoragePanel: React.FC<StoragePanelProps> = ({ onUnsavedChange, saveTriggerRef }) => {
  const handleRetentionDirty = useCallback(
    (dirty: boolean) => onUnsavedChange?.(dirty ? ['Log Retention Policy'] : []),
    [onUnsavedChange]
  );
  const [storageMetrics, setStorageMetrics] = useState<StorageMetricsResponse | null>(null);
  const [retentionDays, setRetentionDays] = useState<number>(14);
  const [maxRetentionDays, setMaxRetentionDays] = useState<number | undefined>(30);
  const [retentionOverridden, setRetentionOverridden] = useState<boolean>(false);
  const [backupBeforeMigration, setBackupBeforeMigration] = useState<boolean>(true);
  const [backupOverridden, setBackupOverridden] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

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
      setRetentionOverridden(Boolean(settRes.retention_overridden));
      setBackupBeforeMigration(settRes.backup_before_migration ?? true);
      setBackupOverridden(Boolean(settRes.backup_before_migration_overridden));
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

  return (
    <div className="max-w-5xl mx-auto p-3 sm:p-6 space-y-6 sm:space-y-8">
      {/* Header */}
      <div>
        <h2 className="text-base font-bold text-fg-strong flex items-center gap-2">
          <Database className="w-5 h-5 text-accent-500" />
          <span>Storage & Retention</span>
        </h2>
      </div>

      {errorMsg && (
        <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
          <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
          <span>{errorMsg}</span>
        </div>
      )}

      {/* Storage & Retention Section */}
      <section className="space-y-4">
        <StorageCard metrics={storageMetrics} />
        <TopSourcesCard />
        {retentionDays !== undefined && (
          <RetentionSlider
            retentionDays={retentionDays}
            maxRetentionDays={maxRetentionDays}
            retentionOverridden={retentionOverridden}
            onSaveRetention={handleSaveRetention}
            onPruneCompleted={loadAllData}
            onDirtyChange={handleRetentionDirty}
            saveTriggerRef={saveTriggerRef}
          />
        )}

        <DatabaseBackupsCard
          backupBeforeMigration={backupBeforeMigration}
          backupBeforeMigrationOverridden={backupOverridden}
          onSaveBackupBeforeMigration={handleSaveBackupBeforeMigration}
          onBackupsChanged={reloadStorageMetrics}
        />

        <StorageTrendChart history={storageMetrics?.history || []} />

        {/* Reference more than a control, so it sits low on the page, beside deleting logs */}
        <LogFilesCard files={storageMetrics?.log_files ?? []} retentionDays={storageMetrics?.retention_days} />

        <DeleteLogsCard onLogsDeleted={loadAllData} />
      </section>
    </div>
  );
};

export default StoragePanel;

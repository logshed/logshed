import React from 'react';
import { LABEL_CLASS } from '../common/Field.tsx';
import { MultiSelectDropdown } from '../common/MultiSelectDropdown.tsx';

/** Optional host and app targets of a maintenance window (no target: every alert). */
export interface MaintenanceScope {
  targetHost: string;
  targetApp: string;
}

export const EMPTY_MAINTENANCE_SCOPE: MaintenanceScope = { targetHost: '', targetApp: '' };

export const hasMaintenanceTarget = (scope: { targetHost?: string | null; targetApp?: string | null }): boolean =>
  Boolean(scope.targetHost?.trim() || scope.targetApp?.trim());

/** A short description of a window's scope, for the session and schedule rows. */
export function describeMaintenanceScope(window: {
  target_app?: string | null;
  target_host?: string | null;
}): string {
  const targets = [window.target_host && `host ${window.target_host}`, window.target_app && `app ${window.target_app}`]
    .filter(Boolean)
    .join(', ');
  return targets ? `Silences ${targets}` : 'Silences every alert';
}

interface MaintenanceScopeFieldsProps {
  idPrefix: string;
  value: MaintenanceScope;
  onChange: (next: MaintenanceScope) => void;
  availableHosts?: string[];
  availableApps?: string[];
}

/** Optional host and app targets of a maintenance window. */
export const MaintenanceScopeFields: React.FC<MaintenanceScopeFieldsProps> = ({
  idPrefix,
  value,
  onChange,
  availableHosts = [],
  availableApps = [],
}) => {
  const targeted = hasMaintenanceTarget(value);
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <span id={`${idPrefix}-host-label`} className={LABEL_CLASS}>Host (Optional)</span>
          <MultiSelectDropdown
            label="Host"
            placeholder="Every host"
            options={availableHosts}
            selected={value.targetHost.trim() ? [value.targetHost.trim()] : []}
            onChange={(next) => onChange({ ...value, targetHost: next[0] ?? '' })}
            allowCustomInput={true}
            singleSelect={true}
            variant="form"
            labelledBy={`${idPrefix}-host-label`}
          />
        </div>
        <div>
          <span id={`${idPrefix}-app-label`} className={LABEL_CLASS}>App (Optional)</span>
          <MultiSelectDropdown
            label="App"
            placeholder="Every app"
            options={availableApps}
            selected={value.targetApp.trim() ? [value.targetApp.trim()] : []}
            onChange={(next) => onChange({ ...value, targetApp: next[0] ?? '' })}
            allowCustomInput={true}
            singleSelect={true}
            variant="form"
            labelledBy={`${idPrefix}-app-label`}
          />
        </div>
      </div>
      <p className="text-[11px] text-fg-muted" data-testid={`${idPrefix}-scope-help`}>
        {targeted
          ? 'Logs from the target (a name, an IP or a pattern such as nas* or 192.168.1.*) are stored and shown but count towards no alert rule, so only its alerts are held back.'
          : 'With no host or app, every alert notification is held back.'}
      </p>
    </div>
  );
};

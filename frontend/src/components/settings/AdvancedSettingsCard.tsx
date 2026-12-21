import React, { useEffect, useMemo } from 'react';
import {
  Sliders,
  Cpu,
  Bell,
  Server,
} from 'lucide-react';
import { Card, CardHeader } from '../common/Card.tsx';
import { Checkbox, TextField } from '../common/Field.tsx';
import { CardSaveFooter } from '../common/CardSaveFooter.tsx';
import { EnvLock, lockedBy } from '../common/EnvLock.tsx';
import { SystemSettings } from '../../types.ts';
import { useCardSave } from './useCardSave.ts';
import { useSavedForm } from './useSavedForm.ts';

interface AdvancedValues {
  ai_timeout: number;
  allow_private_notification_targets: boolean;
  syslog_max_tcp_connections: number;
  syslog_max_tcp_connections_per_ip: number;
  syslog_tcp_inactivity_timeout: number;
}

const ADVANCED_DEFAULTS: AdvancedValues = {
  ai_timeout: 45.0,
  allow_private_notification_targets: true,
  syslog_max_tcp_connections: 250,
  syslog_max_tcp_connections_per_ip: 20,
  syslog_tcp_inactivity_timeout: 0.0,
};

const advancedValues = (s: SystemSettings): AdvancedValues => ({
  ai_timeout: s.ai_timeout ?? ADVANCED_DEFAULTS.ai_timeout,
  allow_private_notification_targets: s.allow_private_notification_targets ?? true,
  syslog_max_tcp_connections: s.syslog_max_tcp_connections ?? 250,
  syslog_max_tcp_connections_per_ip: s.syslog_max_tcp_connections_per_ip ?? 20,
  syslog_tcp_inactivity_timeout: s.syslog_tcp_inactivity_timeout ?? 0.0,
});

export interface AdvancedSettingsCardProps {
  settings: SystemSettings | null;
  onSettingsSaved: () => Promise<void> | void;
  onDirtyChange?: (dirty: boolean) => void;
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
}

export const AdvancedSettingsCard: React.FC<AdvancedSettingsCardProps> = ({
  settings,
  onSettingsSaved,
  onDirtyChange,
  saveTriggerRef,
}) => {
  const savedValues = useMemo(() => (settings ? advancedValues(settings) : null), [settings]);
  const form = useSavedForm<AdvancedValues>(savedValues, ADVANCED_DEFAULTS);
  const {
    ai_timeout: aiTimeout,
    allow_private_notification_targets: allowPrivate,
    syslog_max_tcp_connections: syslogMaxTcpConnections,
    syslog_max_tcp_connections_per_ip: syslogMaxTcpPerIp,
    syslog_tcp_inactivity_timeout: syslogTcpInactivityTimeout,
  } = form.values;
  const isDirty = form.isDirty;
  // A setting an environment variable sets shows the variable's value and cannot be edited
  const lock = (key: keyof AdvancedValues) => lockedBy(settings, key);

  const saveState = useCardSave('Failed to save advanced system settings.');

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  const handleReset = () => {
    form.reset();
    saveState.clear();
  };

  // Resolves true when the edits were saved (or there was nothing to save), false on a validation
  // or save failure, so a navigation guard knows whether it may continue.
  const performSave = async (): Promise<boolean> => {
    if (!settings) return true;
    return saveState.save(form.changes(), {
      validate: () => {
        if (aiTimeout <= 0) return 'Request Timeout must be greater than 0 seconds.';
        if (aiTimeout > 3600) return 'Request Timeout can be at most 3600 seconds.';
        if (syslogMaxTcpConnections < 1) return 'Max Concurrent TCP Connections must be at least 1.';
        if (syslogMaxTcpPerIp < 1) return 'Max TCP Connections per IP must be at least 1.';
        if (syslogTcpInactivityTimeout < 0) return 'Client Inactivity Timeout cannot be negative.';
        if (syslogTcpInactivityTimeout > 86400) return 'Client Inactivity Timeout can be at most 86400 seconds.';
        return null;
      },
      onSaved: onSettingsSaved,
    });
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    await performSave();
  };

  // Expose the save so a navigation guard (Save & Continue) can trigger it.
  useEffect(() => {
    if (saveTriggerRef) {
      saveTriggerRef.current = performSave;
    }
    return () => {
      if (saveTriggerRef) {
        saveTriggerRef.current = null;
      }
    };
  });

  return (
    <Card>
      <CardHeader
        icon={<Sliders />}
        title="Advanced System Settings"
      />

      <form onSubmit={handleSave} className="space-y-6">
        {/* Section 1: AI Engine Limits */}
        <div className="space-y-3">
          <h4 className="text-xs font-semibold text-fg-soft flex items-center gap-2">
            <Cpu className="w-3.5 h-3.5 text-accent-400" />
            <span>AI Engine Limits</span>
          </h4>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <TextField
              label="Request Timeout (seconds)"
              id="ai-timeout"
              type="number"
              min={5}
              max={3600}
              step={5}
              value={aiTimeout}
              onChange={(e) => form.set('ai_timeout', parseFloat(e.target.value) || 5)}
              disabled={Boolean(lock('ai_timeout'))}
              hint={lock('ai_timeout') && <EnvLock envVar={lock('ai_timeout')} />}
              required
              help="Applies to every AI provider."
            />
          </div>
        </div>

        {/* Section 2: Notifications & Webhooks */}
        <div className="space-y-3 pt-3 border-t border-line-subtle">
          <h4 className="text-xs font-semibold text-fg-soft flex items-center gap-2">
            <Bell className="w-3.5 h-3.5 text-accent-400" />
            <span>Notifications & Webhooks</span>
          </h4>
          <div className="space-y-1.5">
            <Checkbox
              label="Allow Local / LAN Webhook Targets"
              checked={allowPrivate}
              disabled={Boolean(lock('allow_private_notification_targets'))}
              aria-describedby={lock('allow_private_notification_targets') ? 'env-lock-allow-private-notification-targets' : undefined}
              onChange={(e) => form.set('allow_private_notification_targets', e.target.checked)}
              help="Allows notification targets on private IPv4 and IPv6 ranges and local names, such as a Gotify or Home Assistant on your network."
            />
            {lock('allow_private_notification_targets') && (
              <div>
                <EnvLock id="env-lock-allow-private-notification-targets" envVar={lock('allow_private_notification_targets')} />
              </div>
            )}
          </div>
        </div>

        {/* Section 3: Syslog TCP Connection Limits */}
        <div className="space-y-3 pt-3 border-t border-line-subtle">
          <h4 className="text-xs font-semibold text-fg-soft flex items-center gap-2">
            <Server className="w-3.5 h-3.5 text-accent-400" />
            <span>Syslog TCP Connection Limits</span>
          </h4>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <TextField
              label="Max Concurrent TCP Connections"
              id="syslog-max-tcp-connections"
              type="number"
              min={1}
              value={syslogMaxTcpConnections}
              onChange={(e) => form.set('syslog_max_tcp_connections', parseInt(e.target.value, 10) || 1)}
              disabled={Boolean(lock('syslog_max_tcp_connections'))}
              hint={lock('syslog_max_tcp_connections') && <EnvLock envVar={lock('syslog_max_tcp_connections')} />}
              required
            />

            <TextField
              label="Max TCP Connections per IP"
              id="syslog-max-tcp-connections-per-ip"
              type="number"
              min={1}
              value={syslogMaxTcpPerIp}
              onChange={(e) => form.set('syslog_max_tcp_connections_per_ip', parseInt(e.target.value, 10) || 1)}
              disabled={Boolean(lock('syslog_max_tcp_connections_per_ip'))}
              hint={lock('syslog_max_tcp_connections_per_ip') && <EnvLock envVar={lock('syslog_max_tcp_connections_per_ip')} />}
              required
              help="The most connections one sender address may hold open at once. The IPv6 addresses of one /64 network also share half of Max Concurrent TCP Connections. A sender over either limit is refused and a warning is logged."
            />

            <TextField
              label="Client Inactivity Timeout (seconds)"
              id="syslog-tcp-inactivity-timeout"
              type="number"
              min={0}
              max={86400}
              step={5}
              value={syslogTcpInactivityTimeout}
              onChange={(e) => form.set('syslog_tcp_inactivity_timeout', parseFloat(e.target.value) || 0.0)}
              disabled={Boolean(lock('syslog_tcp_inactivity_timeout'))}
              hint={lock('syslog_tcp_inactivity_timeout') && <EnvLock envVar={lock('syslog_tcp_inactivity_timeout')} />}
              required
              help="0 keeps connections open with no time limit. These settings apply at once, without a restart."
            />
          </div>
        </div>

        <CardSaveFooter
          cardName="Advanced System Settings"
          isDirty={isDirty}
          state={saveState}
          onDiscard={handleReset}
        />
      </form>
    </Card>
  );
};

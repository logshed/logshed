import { NotificationChannel } from '../types.ts';
import { compareNames } from './sortNames.ts';

// The Notification Target pickers (the alert rule dialog and Presets) list every enabled target as
// '', each channel by id, and last "None", which records to History without notifying.
const HISTORY_ONLY = 'none';

export const HISTORY_ONLY_LABEL = 'None (History only)';
// What the rules list shows as a History-only rule's target
export const HISTORY_ONLY_TARGET = 'History only';

export function targetChannelOptions(channels: NotificationChannel[]): { value: string; label: string }[] {
  const sorted = [...channels].sort((a, b) => compareNames(a.name, b.name) || a.id - b.id);
  return [
    { value: '', label: 'All Enabled Targets' },
    ...sorted.map((ch) => ({ value: String(ch.id), label: `${ch.name}${ch.is_enabled ? '' : ' (Disabled)'}` })),
    { value: HISTORY_ONLY, label: HISTORY_ONLY_LABEL },
  ];
}

export function targetChannelValue(notify: boolean, channelId: number | null): string {
  return notify ? String(channelId ?? '') : HISTORY_ONLY;
}

export function parseTargetChannel(value: string): { notify: boolean; channelId: number | null } {
  if (value === HISTORY_ONLY) return { notify: false, channelId: null };
  return { notify: true, channelId: value ? Number(value) : null };
}

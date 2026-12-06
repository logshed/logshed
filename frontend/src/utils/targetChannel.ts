import { NotificationChannel } from '../types.ts';

// The Target Channel pickers (the alert rule dialog and Presets) list every enabled channel as
// '', each channel by id, and last "None", which records to History without notifying.
const HISTORY_ONLY = 'none';

export const HISTORY_ONLY_LABEL = 'None (History only)';
// What the rules list shows as a History-only rule's target
export const HISTORY_ONLY_TARGET = 'History only';

export function targetChannelOptions(channels: NotificationChannel[]): { value: string; label: string }[] {
  return [
    { value: '', label: 'All Enabled Channels' },
    ...channels.map((ch) => ({ value: String(ch.id), label: `${ch.name}${ch.is_enabled ? '' : ' (Disabled)'}` })),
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

import React, { useEffect, useState } from 'react';
import { Calendar, Send } from 'lucide-react';
import { NotificationChannel, SystemSettings } from '../../types.ts';
import { sendDailyDigest } from '../../api/notifications.ts';
import { formatLocalTimestamp } from '../../utils/formatters.ts';
import { SelectDropdown } from '../common/SelectDropdown.tsx';
import { compareNames } from '../../utils/sortNames.ts';
import { Button } from '../common/Button.tsx';
import { Card, CardHeader } from '../common/Card.tsx';
import { Checkbox, Field, SELECT_FIELD_CLASS, TextField } from '../common/Field.tsx';
import { FeedbackBanner, type Feedback } from './FeedbackBanner.tsx';

export interface DailyDigestCardProps {
  settings: SystemSettings | null;
  channels: NotificationChannel[];
  digestEnabled: boolean;
  onDigestEnabledChange: (enabled: boolean) => void;
  digestChannelId: number | null;
  onDigestChannelIdChange: (channelId: number | null) => void;
  digestScheduleTime: string;
  onDigestScheduleTimeChange: (time: string) => void;
  isSavingSettings: boolean;
  /** Saves the card's fields (Enter in one of them, or the Save in the footer). */
  onSubmit?: () => void;
  /** Save and Discard, at the card's foot. */
  footer?: React.ReactNode;
}

/**
 * The Daily Digest card, below Notification Targets: on or off, its target and time (saved with the
 * card's own Save), the last run, and Send Digest Now.
 */
export const DailyDigestCard: React.FC<DailyDigestCardProps> = ({
  settings,
  channels,
  digestEnabled,
  onDigestEnabledChange,
  digestChannelId,
  onDigestChannelIdChange,
  digestScheduleTime,
  onDigestScheduleTimeChange,
  isSavingSettings,
  onSubmit,
  footer,
}) => {
  const [feedback, onFeedback] = useState<Feedback | null>(null);
  const serverTimezone = settings?.server_timezone || undefined;
  const [scheduleTimeError, setScheduleTimeError] = useState<string | null>(null);
  const [digestLastRun, setDigestLastRun] = useState<string | null>(null);
  const [isSendingDigest, setIsSendingDigest] = useState<boolean>(false);

  useEffect(() => {
    if (settings) {
      setDigestLastRun(settings.daily_digest_last_run ?? null);
    }
  }, [settings]);

  const hasActiveChannel = channels.some((c) => c.is_enabled);

  const handleSendDigestNow = async () => {
    try {
      setIsSendingDigest(true);
      onFeedback(null);
      const res = await sendDailyDigest();
      if (res.status === 'ok') {
        const channelLabel = res.channel_id
          ? (channels.find((c) => c.id === res.channel_id)?.name || `Channel #${res.channel_id}`)
          : hasActiveChannel
          ? 'All Enabled Channels'
          : null;
        if (channelLabel && !res.notification_sent) {
          onFeedback({
            text: `Digest saved to History, but delivery to ${channelLabel} failed (${res.total_logs.toLocaleString()} logs). Check the target and try again.`,
            isError: true,
          });
        } else {
          const successMessage = channelLabel
            ? `Daily digest dispatched successfully to ${channelLabel} and saved to History (${res.total_logs.toLocaleString()} logs).`
            : `Daily digest generated and saved to History (${res.total_logs.toLocaleString()} logs).`;
          onFeedback({
            text: successMessage,
            isError: false,
          });
        }
        if (res.triggered_at) {
          setDigestLastRun(res.triggered_at);
        }
      } else {
        onFeedback({
          text: 'Failed to dispatch daily digest.',
          isError: true,
        });
      }
    } catch (err: any) {
      onFeedback({
        text: err.message || 'Failed to dispatch daily digest.',
        isError: true,
      });
    } finally {
      setIsSendingDigest(false);
    }
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit?.();
      }}
    >
    <Card>
      <CardHeader
        icon={<Calendar />}
        title="Daily Digest"
        help="A daily summary of the last 24 hours: log volume, the top error sources, the busiest senders and the change in database size."
        actions={
          <Button
            size="sm"
            onClick={handleSendDigestNow}
            disabled={isSendingDigest || isSavingSettings}
            title="Dispatch a daily digest immediately using current 24-hour analytical rollup"
            icon={<Send className={`w-3 h-3 text-accent-400 ${isSendingDigest ? 'animate-pulse' : ''}`} />}
          >
            {isSendingDigest ? 'Sending...' : 'Send Digest Now'}
          </Button>
        }
      />

      <FeedbackBanner feedback={feedback} onDismiss={() => onFeedback(null)} />

      <div className="p-3.5 bg-canvas/60 rounded-lg border border-line-subtle space-y-3">
        {/* Enable checkbox */}
        <div>
          <label className="flex items-start gap-2 text-xs select-none cursor-pointer text-fg-soft">
            <Checkbox
              checked={digestEnabled}
              disabled={isSavingSettings}
              onChange={(e) => onDigestEnabledChange(e.target.checked)}
              className="mt-0.5"
            />
            <div>
              <span className="font-medium">Enable 24-hour daily digest rollup</span>
              {!hasActiveChannel && (
                <p className="text-[11px] text-fg-muted mt-0.5">
                  No active notification target: digests are kept in History only.
                </p>
              )}
            </div>
          </label>
        </div>

        {/* Configuration options */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
          <Field label="Target Channel" id="digest-target-channel" className="min-w-0">
            {({ id, labelId }) => (
              <SelectDropdown
                variant="panel"
                fieldClassName={SELECT_FIELD_CLASS}
                id={id}
                labelledBy={labelId}
                label="Target Channel"
                options={[
                  { value: '', label: hasActiveChannel ? 'All Enabled Channels' : 'None (History only)' },
                  ...[...channels]
                    .sort((a, b) => compareNames(a.name, b.name) || a.id - b.id)
                    .map((ch) => ({
                      value: String(ch.id),
                      label: `Channel: ${ch.name}${ch.is_enabled ? '' : ' (Disabled)'}`,
                    })),
                ]}
                value={String(digestChannelId ?? '')}
                disabled={!digestEnabled || !hasActiveChannel || isSavingSettings}
                onChange={(v) => onDigestChannelIdChange(v ? Number(v) : null)}
              />
            )}
          </Field>

          <TextField
            label={
              <>
                Schedule Time{' '}
                {/* The digest runs on the server clock (TZ), not the browser's */}
                <span className="font-mono">({serverTimezone || 'server time'})</span>
              </>
            }
            hint="24-hour format (e.g. 09:00)."
            error={scheduleTimeError}
            className="min-w-0"
            mono
            type="text"
            id="digest-schedule-time"
            value={digestScheduleTime}
            placeholder="HH:MM"
            maxLength={5}
            disabled={!digestEnabled || isSavingSettings}
            onChange={(e) => {
              onDigestScheduleTimeChange(e.target.value);
              setScheduleTimeError(null);
            }}
            onBlur={() => {
              const val = digestScheduleTime;
              if (!val || val.trim() === '') {
                setScheduleTimeError(null);
                return;
              }
              if (!/^([01]\d|2[0-3]):([0-5]\d)$/.test(val)) {
                setScheduleTimeError('Enter a valid 24-hour time, e.g. 09:00 or 23:30.');
                return;
              }
              setScheduleTimeError(null);
            }}
          />
        </div>

        {digestLastRun && (
          <div className="text-[11px] text-fg-muted pt-1 font-mono flex items-center gap-1.5">
            <span>Last scheduled run:</span>
            <span className="text-fg-muted">{formatLocalTimestamp(digestLastRun, true, serverTimezone)}</span>
          </div>
        )}
      </div>
      {footer}
    </Card>
    </form>
  );
};

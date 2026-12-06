import React, { useId, useState, useLayoutEffect, useMemo } from 'react';
import { Sparkles, RefreshCw, ExternalLink, TextSelect, RotateCcw } from 'lucide-react';
import { AlertGroupBy, AlertRule, AlertRuleCreate, AlertRuleType, AlertRuleUpdate, NotificationChannel } from '../../types.ts';
import { createAlertRule, previewAlertRule, resetAlertRuleCounter, updateAlertRule } from '../../api/alerts.ts';
import { RulePreviewPanel } from './RulePreviewPanel.tsx';
import { SilenceSourcesPanel } from './SilenceSourcesPanel.tsx';
import { MultiSelectDropdown } from '../common/MultiSelectDropdown.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { Modal } from '../common/Modal.tsx';
import { SEVERITIES } from '../common/SeverityBadge.tsx';
import { moreSevereLabel } from '../../utils/severityLabels.ts';
import { UnsavedChangesModal } from '../common/UnsavedChangesModal.tsx';
import { Button, buttonClass } from '../common/Button.tsx';
import { Checkbox, CHECKBOX_CLASS, controlClass, FieldLabel, LABEL_TEXT_CLASS, SELECT_FIELD_CLASS, TextArea } from '../common/Field.tsx';
import { HelpTip } from '../common/HelpTip.tsx';
import { RULE_FILTER_MAX_LENGTH } from '../../utils/fieldLimits.ts';
import { alertPatternFromSelection, useSelectionPattern } from '../../utils/selectionPattern.ts';
import { joinPatternList, splitPatternList } from '../../utils/patternList.ts';
import { Tooltip } from '../common/Tooltip.tsx';
import { parseTargetChannel, targetChannelOptions, targetChannelValue } from '../../utils/targetChannel.ts';

/** Starting values for a new rule created from a log ("Create Alert Rule" in the log detail drawer). */
export interface AlertRulePrefill {
  name?: string;
  filterApps?: string[];
  filterHosts?: string[];
  /** The log message, shown read-only under the pattern field so the user can select the part to match. */
  referenceMessage?: string;
}

const EMPTY_APPS: string[] = [];

/** Text that reads like a regular expression: an operator, or a backslash code such as \d or \b. */
const LOOKS_LIKE_REGEX = /[*+?[\](){}^$|]|\\[dDwWsSbB.]/;

const RULE_TYPE_OPTIONS: SelectOption[] = [
  { value: 'threshold', label: 'Threshold (Sliding Window)' },
  { value: 'pattern', label: 'Pattern (Immediate Match)' },
  { value: 'rate', label: 'Rate Spike (Logs / Second)' },
  { value: 'silence', label: 'Quiet Source (No Logs for a While)' },
];

const GROUP_BY_OPTIONS: SelectOption[] = [
  { value: '', label: 'Together (all matching logs)' },
  { value: 'host', label: 'Per host' },
  { value: 'app', label: 'Per app' },
  { value: 'host_app', label: 'Per host and app' },
];

const GROUP_BY_PREVIEW_LABELS: Record<AlertGroupBy, string> = {
  host: 'per-host',
  app: 'per-app',
  host_app: 'per-host and app',
};

/** A quiet-source rule's window, in minutes: 5 minutes to 7 days (the server's limits). */
const SILENCE_MIN_MINUTES = 5;
const SILENCE_MAX_MINUTES = 7 * 24 * 60;
const SILENCE_DEFAULT_SECONDS = 30 * 60;
/** The other types count logs in a window of at most a day. */
const MAX_WINDOW_SECONDS = 86400;

const SEVERITY_FILTER_OPTIONS: SelectOption[] = [
  { value: '', label: 'Any Severity' },
  ...SEVERITIES.map((s) => ({ value: String(s.value), label: moreSevereLabel(s.value) })),
];

export interface AlertRuleModalProps {
  isOpen: boolean;
  ruleToEdit: AlertRule | null;
  channels: NotificationChannel[];
  availableApps: string[];
  /** Host names and addresses for the host filter list (the Console's host list). */
  availableHosts?: string[];
  /** Host names in availableHosts that devices reported for themselves (no alias set), with the addresses that sent each. */
  selfReportedHosts?: Record<string, string[]>;
  isAiConfigured?: boolean;
  /** Used only when creating a rule (ruleToEdit is null). */
  prefill?: AlertRulePrefill | null;
  onNavigateToSettings?: () => void;
  onClose: () => void;
  onSuccess: (savedRule: AlertRule) => void;
  /** After the editor's Reset counter to 0: the rule with its count at 0 (the editor stays open). */
  onCounterReset?: (rule: AlertRule) => void;
}

export const AlertRuleModal: React.FC<AlertRuleModalProps> = ({
  isOpen,
  ruleToEdit,
  channels,
  availableApps,
  availableHosts = EMPTY_APPS,
  selfReportedHosts,
  isAiConfigured = true,
  prefill,
  onNavigateToSettings,
  onClose,
  onSuccess,
  onCounterReset,
}) => {
  const activePrefill = ruleToEdit ? null : prefill || null;
  const initialName = activePrefill?.name || '';
  const initialFilterApps = activePrefill?.filterApps || EMPTY_APPS;
  const initialFilterHosts = activePrefill?.filterHosts || EMPTY_APPS;
  const referenceMessage = activePrefill?.referenceMessage || '';
  // Ties each visible label to its field (htmlFor and id)
  const fieldId = useId();
  const [formName, setFormName] = useState<string>('');
  // The rule's trigger count, shown on the editor's reset button
  const [currentCount, setCurrentCount] = useState<number>(0);
  const [isResetting, setIsResetting] = useState<boolean>(false);
  // Shown beside the reset button, which sits at the bottom of a long form
  const [resetError, setResetError] = useState<string | null>(null);
  const [formRuleType, setFormRuleType] = useState<AlertRuleType>('threshold');
  const [formChannelId, setFormChannelId] = useState<number | null>(null);
  // Off: the rule only records to History (Target Channel "None")
  const [formNotify, setFormNotify] = useState<boolean>(true);
  const [formFilterApps, setFormFilterApps] = useState<string[]>([]);
  const [formFilterHosts, setFormFilterHosts] = useState<string[]>([]);
  const [formFilterSeverity, setFormFilterSeverity] = useState<number | ''>('');
  const [formMatchPattern, setFormMatchPattern] = useState<string>('');
  const [formIsRegex, setFormIsRegex] = useState<boolean>(false);
  const [formThresholdCount, setFormThresholdCount] = useState<number | ''>(1);
  const [formWindowSeconds, setFormWindowSeconds] = useState<number | ''>(60);
  const [formCooldownSeconds, setFormCooldownSeconds] = useState<number | ''>(300);
  const [formAiEnrichment, setFormAiEnrichment] = useState<boolean>(false);
  const [formIsEnabled, setFormIsEnabled] = useState<boolean>(true);
  const [formNotifyRecovery, setFormNotifyRecovery] = useState<boolean>(true);
  const [formGroupBy, setFormGroupBy] = useState<AlertGroupBy | ''>('');
  const [formError, setFormError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [showDiscardConfirm, setShowDiscardConfirm] = useState<boolean>(false);
  const selection = useSelectionPattern(alertPatternFromSelection, formIsRegex);
  const resetSelection = selection.reset;
  // Ticking or unticking the regex box rewrites a pattern still as the selection put it in
  const changeIsRegex = (next: boolean) => {
    const rewritten = selection.toggled(formMatchPattern, next);
    if (rewritten !== null) setFormMatchPattern(rewritten);
    setFormIsRegex(next);
  };

  // Fill the form on open. A layout effect, so it is filled before it is first shown and nothing
  // typed at once is overwritten.
  useLayoutEffect(() => {
    if (!isOpen) {
      setShowDiscardConfirm(false);
      return;
    }
    setShowDiscardConfirm(false);
    resetSelection();

    setCurrentCount(ruleToEdit?.trigger_count ?? 0);
    setResetError(null);
    if (ruleToEdit) {
      setFormName(ruleToEdit.name);
      setFormRuleType(ruleToEdit.rule_type);
      setFormChannelId(ruleToEdit.channel_id ?? null);
      setFormNotify(ruleToEdit.notify);
      setFormFilterApps(
        ruleToEdit.filter_app
          ? ruleToEdit.filter_app.split(',').map((s) => s.trim()).filter(Boolean)
          : []
      );
      setFormFilterHosts(splitPatternList(ruleToEdit.filter_host));
      setFormFilterSeverity(
        ruleToEdit.filter_severity !== null && ruleToEdit.filter_severity !== undefined
          ? ruleToEdit.filter_severity
          : ''
      );
      setFormMatchPattern(ruleToEdit.match_pattern || '');
      setFormIsRegex(Boolean(ruleToEdit.is_regex));
      setFormThresholdCount(ruleToEdit.threshold_count);
      setFormWindowSeconds(ruleToEdit.window_seconds);
      setFormCooldownSeconds(ruleToEdit.cooldown_seconds);
      setFormAiEnrichment(ruleToEdit.ai_enrichment);
      setFormIsEnabled(ruleToEdit.is_enabled);
      setFormNotifyRecovery(ruleToEdit.notify_recovery);
      setFormGroupBy(ruleToEdit.group_by ?? '');
      setFormError(null);
    } else {
      setFormName(initialName);
      setFormRuleType('threshold');
      setFormChannelId(channels.find((ch) => ch.is_enabled)?.id ?? null);
      setFormNotify(true);
      setFormFilterApps(initialFilterApps);
      setFormFilterHosts(initialFilterHosts);
      setFormFilterSeverity('');
      setFormMatchPattern('');
      setFormIsRegex(false);
      setFormThresholdCount(1);
      setFormWindowSeconds(60);
      setFormCooldownSeconds(300);
      setFormAiEnrichment(false);
      setFormIsEnabled(true);
      setFormNotifyRecovery(true);
      setFormGroupBy('');
      setFormError(null);
    }
  }, [isOpen, ruleToEdit, channels, initialName, initialFilterApps, initialFilterHosts, resetSelection]);

  const hostPattern = joinPatternList(formFilterHosts);
  const hostListTooLong = hostPattern.length > RULE_FILTER_MAX_LENGTH;
  const selfReportedKeys = useMemo(
    () => new Set(Object.keys(selfReportedHosts || {}).map((name) => name.toLowerCase())),
    [selfReportedHosts]
  );
  const isSelfReported = (host: string) => selfReportedKeys.has(host.trim().toLowerCase());

  const isDirty = useMemo(() => {
    if (!isOpen) return false;
    if (ruleToEdit) {
      const initialApps = ruleToEdit.filter_app
        ? ruleToEdit.filter_app.split(',').map((s) => s.trim()).filter(Boolean)
        : [];
      const appsChanged =
        formFilterApps.length !== initialApps.length ||
        formFilterApps.some((app, i) => app !== initialApps[i]);
      const initialSeverity =
        ruleToEdit.filter_severity !== null && ruleToEdit.filter_severity !== undefined
          ? ruleToEdit.filter_severity
          : '';
      return (
        formName !== ruleToEdit.name ||
        formRuleType !== ruleToEdit.rule_type ||
        formChannelId !== (ruleToEdit.channel_id ?? null) ||
        formNotify !== ruleToEdit.notify ||
        appsChanged ||
        hostPattern !== joinPatternList(splitPatternList(ruleToEdit.filter_host)) ||
        formFilterSeverity !== initialSeverity ||
        formMatchPattern !== (ruleToEdit.match_pattern || '') ||
        formIsRegex !== Boolean(ruleToEdit.is_regex) ||
        formThresholdCount !== ruleToEdit.threshold_count ||
        formWindowSeconds !== ruleToEdit.window_seconds ||
        formCooldownSeconds !== ruleToEdit.cooldown_seconds ||
        formAiEnrichment !== ruleToEdit.ai_enrichment ||
        formIsEnabled !== ruleToEdit.is_enabled ||
        formNotifyRecovery !== ruleToEdit.notify_recovery ||
        formGroupBy !== (ruleToEdit.group_by ?? '')
      );
    } else {
      const initialChannel = channels.find((ch) => ch.is_enabled)?.id ?? null;
      const appsChanged =
        formFilterApps.length !== initialFilterApps.length ||
        formFilterApps.some((app, i) => app !== initialFilterApps[i]);
      return (
        formName !== initialName ||
        formRuleType !== 'threshold' ||
        formChannelId !== initialChannel ||
        formNotify !== true ||
        appsChanged ||
        hostPattern !== joinPatternList(initialFilterHosts) ||
        formFilterSeverity !== '' ||
        formMatchPattern !== '' ||
        formIsRegex !== false ||
        formThresholdCount !== 1 ||
        formWindowSeconds !== 60 ||
        formCooldownSeconds !== 300 ||
        formAiEnrichment !== false ||
        formIsEnabled !== true ||
        formNotifyRecovery !== true ||
        formGroupBy !== ''
      );
    }
  }, [
    isOpen,
    ruleToEdit,
    channels,
    initialName,
    initialFilterApps,
    initialFilterHosts,
    hostPattern,
    formName,
    formRuleType,
    formChannelId,
    formNotify,
    formFilterApps,
    formFilterSeverity,
    formMatchPattern,
    formIsRegex,
    formThresholdCount,
    formWindowSeconds,
    formCooldownSeconds,
    formAiEnrichment,
    formIsEnabled,
    formNotifyRecovery,
    formGroupBy,
  ]);

  const isSilence = formRuleType === 'silence';
  // A quiet-source rule's window is set in minutes; the others' in seconds
  const silenceMinutes = formWindowSeconds === '' ? '' : Math.round(Number(formWindowSeconds) / 60);
  const silenceWindowInvalid =
    isSilence &&
    (silenceMinutes === '' || silenceMinutes < SILENCE_MIN_MINUTES || silenceMinutes > SILENCE_MAX_MINUTES);

  // The window limits differ between the types: a window the new type cannot have gets its default
  const changeRuleType = (next: AlertRuleType) => {
    const seconds = formWindowSeconds === '' ? 0 : Number(formWindowSeconds);
    if (next === 'silence' && seconds < SILENCE_MIN_MINUTES * 60) {
      setFormWindowSeconds(SILENCE_DEFAULT_SECONDS);
    } else if (next !== 'silence' && formRuleType === 'silence' && seconds > MAX_WINDOW_SECONDS) {
      setFormWindowSeconds(60);
    }
    if (next !== 'threshold') {
      setFormGroupBy('');
    }
    setFormRuleType(next);
  };

  const handleCloseAttempt = () => {
    if (showDiscardConfirm) return;
    if (isDirty) {
      setShowDiscardConfirm(true);
    } else {
      onClose();
    }
  };

  const handleResetCounter = async () => {
    if (!ruleToEdit) return;
    setIsResetting(true);
    setResetError(null);
    try {
      const updated = await resetAlertRuleCounter(ruleToEdit.id);
      setCurrentCount(0);
      onCounterReset?.(updated);
    } catch (err: any) {
      setResetError(err.message || 'Failed to reset the counter.');
    } finally {
      setIsResetting(false);
    }
  };

  const handleSaveRule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formName.trim()) {
      setFormError('Rule name is required.');
      return;
    }
    if (hostListTooLong) return;
    if (silenceWindowInvalid) {
      setFormError(`The window must be between ${SILENCE_MIN_MINUTES} minutes and 7 days (${SILENCE_MAX_MINUTES.toLocaleString()} minutes).`);
      return;
    }

    setIsSubmitting(true);
    setFormError(null);

    const filterAppPayload = formFilterApps.length > 0 ? formFilterApps.join(', ') : null;
    const filterHostPayload = hostPattern || null;
    const finalCooldown = formCooldownSeconds === '' ? 0 : Number(formCooldownSeconds);
    const finalThreshold = formThresholdCount === '' ? 1 : Number(formThresholdCount);
    const finalWindow = formWindowSeconds === '' ? 60 : Number(formWindowSeconds);
    // A quiet-source rule matches no log: no severity, pattern or AI analysis
    const finalSeverity = isSilence || formFilterSeverity === '' ? null : Number(formFilterSeverity);
    const finalPattern = !isSilence && formMatchPattern.trim() ? formMatchPattern.trim() : null;
    const finalAi = isSilence ? false : formAiEnrichment;

    try {
      if (ruleToEdit) {
        const cooldownModified = ruleToEdit.cooldown_seconds !== finalCooldown;
        const updatePayload: AlertRuleUpdate = {
          name: formName.trim(),
          rule_type: formRuleType,
          channel_id: formNotify ? formChannelId : null,
          notify: formNotify,
          filter_app: filterAppPayload,
          filter_host: filterHostPayload,
          filter_severity: finalSeverity,
          match_pattern: finalPattern,
          is_regex: formIsRegex,
          threshold_count: (formRuleType === 'threshold' || formRuleType === 'rate') ? finalThreshold : 1,
          window_seconds: finalWindow,
          cooldown_seconds: finalCooldown,
          ai_enrichment: finalAi,
          is_enabled: formIsEnabled,
          notify_recovery: formNotifyRecovery,
          group_by: formRuleType === 'threshold' && formGroupBy ? formGroupBy : null,
          reset_cooldown: cooldownModified,
        };
        const updated = await updateAlertRule(ruleToEdit.id, updatePayload);
        onSuccess(updated);
      } else {
        const createPayload: AlertRuleCreate = {
          name: formName.trim(),
          rule_type: formRuleType,
          channel_id: formNotify ? formChannelId : null,
          notify: formNotify,
          filter_app: filterAppPayload,
          filter_host: filterHostPayload,
          filter_severity: finalSeverity,
          match_pattern: finalPattern,
          is_regex: formIsRegex,
          threshold_count: (formRuleType === 'threshold' || formRuleType === 'rate') ? finalThreshold : 1,
          window_seconds: finalWindow,
          cooldown_seconds: finalCooldown,
          ai_enrichment: finalAi,
          is_enabled: formIsEnabled,
          notify_recovery: formNotifyRecovery,
          group_by: formRuleType === 'threshold' && formGroupBy ? formGroupBy : null,
        };
        const created = await createAlertRule(createPayload);
        onSuccess(created);
      }
      onClose();
    } catch (err: any) {
      setFormError(err.message || 'Failed to save alert rule.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleGoToSettings = () => {
    onClose();
    if (onNavigateToSettings) {
      onNavigateToSettings();
    } else {
      window.history.pushState(null, '', '/settings');
      window.dispatchEvent(new PopStateEvent('popstate'));
    }
  };

  const isEnrichmentDisabled = !isAiConfigured && !ruleToEdit?.ai_enrichment;

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleCloseAttempt}
      title={ruleToEdit ? 'Edit Alert Rule' : 'Create New Alert Rule'}
      maxWidth="max-w-xl"
    >
      <form onSubmit={handleSaveRule} className="space-y-4 text-xs">
        {formError && (
          <div className="p-2.5 bg-danger-950/40 border border-danger-800/60 rounded-sm text-danger-300">
            {formError}
          </div>
        )}

        {/* Rule Name & Doc Link */}
        <div className="space-y-1">
          <div className="flex items-center justify-between">
            <label htmlFor={`${fieldId}-rule-name`} className={LABEL_TEXT_CLASS}>Rule Name</label>
            <Tooltip content="Open Alert Rules Documentation">
              <a
                href="https://github.com/logshed/logshed/blob/main/docs/RULES_GUIDE.md#alert-rules"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-[10px] text-accent-400 hover:underline"
              >
                <span>Rule Guide &amp; Examples</span>
                <ExternalLink className="w-2.5 h-2.5" />
              </a>
            </Tooltip>
          </div>
          <input
            id={`${fieldId}-rule-name`}
            type="text"
            value={formName}
            onChange={(e) => setFormName(e.target.value)}
            placeholder="e.g. Critical Auth Failure Spike"
            required
            autoFocus
            className={controlClass()}
          />
        </div>

        {/* Rule Type & Target Channel */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1">
            <label id={`${fieldId}-rule-type-label`} htmlFor={`${fieldId}-rule-type`} className={LABEL_TEXT_CLASS}>Rule Type</label>
            <SelectDropdown
              variant="panel"
              fieldClassName={SELECT_FIELD_CLASS}
              id={`${fieldId}-rule-type`}
              labelledBy={`${fieldId}-rule-type-label`}
              label="Rule Type"
              options={RULE_TYPE_OPTIONS}
              value={formRuleType}
              onChange={(v) => changeRuleType(v as AlertRuleType)}
            />
          </div>

          <div className="space-y-1">
            <label id={`${fieldId}-target-channel-label`} htmlFor={`${fieldId}-target-channel`} className={LABEL_TEXT_CLASS}>Target Channel</label>
            <SelectDropdown
              variant="panel"
              fieldClassName={SELECT_FIELD_CLASS}
              id={`${fieldId}-target-channel`}
              labelledBy={`${fieldId}-target-channel-label`}
              label="Target Channel"
              options={targetChannelOptions(channels)}
              value={targetChannelValue(formNotify, formChannelId)}
              onChange={(v) => {
                const target = parseTargetChannel(v);
                setFormNotify(target.notify);
                setFormChannelId(target.channelId);
              }}
            />
            {!formNotify ? (
              <p className="text-[11px] text-fg-muted" data-testid="alert-rule-history-only-note">
                Firings are recorded in History; no notification is sent.
              </p>
            ) : channels.length === 0 ? (
              <p className="text-[11px] text-warning-300" data-testid="alert-rule-no-channels-warning">
                No notification targets yet: add one in{' '}
                <button
                  type="button"
                  onClick={handleGoToSettings}
                  className="text-accent-400 hover:text-accent-300 underline font-medium cursor-pointer"
                >
                  Settings &gt; Notifications
                </button>
                .
              </p>
            ) : !channels.some((ch) => ch.is_enabled) ? (
              <p className="text-[11px] text-warning-300" data-testid="alert-rule-no-enabled-channels-warning">
                All notification targets are disabled: enable one in{' '}
                <button
                  type="button"
                  onClick={handleGoToSettings}
                  className="text-accent-400 hover:text-accent-300 underline font-medium cursor-pointer"
                >
                  Settings &gt; Notifications
                </button>
                .
              </p>
            ) : formChannelId !== null && channels.find((ch) => ch.id === formChannelId)?.is_enabled === false ? (
              <p className="text-[11px] text-warning-300" data-testid="alert-rule-disabled-channel-warning">
                This notification target is disabled: enable it in{' '}
                <button
                  type="button"
                  onClick={handleGoToSettings}
                  className="text-accent-400 hover:text-accent-300 underline font-medium cursor-pointer"
                >
                  Settings &gt; Notifications
                </button>
                .
              </p>
            ) : null}
          </div>
        </div>

        {/* Rate Spike options placed directly below Rule Type */}
        {formRuleType === 'rate' && (
          <div className="p-3 bg-surface-hover/60 rounded-lg border border-line-subtle space-y-2">
            <div className="flex items-center gap-2.5 text-[11px] font-medium text-fg-max">
              <span>Rate Spike Settings (Ingestion Volume)</span>
              <HelpTip topic="Rate Spike Settings">
                Fires when incoming volume stays above the rate for the whole window. The alert names the services and
                message patterns behind the spike.
              </HelpTip>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1">
                <FieldLabel htmlFor={`${fieldId}-rate-threshold`} help="Average logs per second that fires the alert.">Rate Threshold (logs / second)</FieldLabel>
                <input
                  id={`${fieldId}-rate-threshold`}
                  type="number"
                  min="1"
                  max="100000"
                  value={formThresholdCount}
                  onChange={(e) =>
                    setFormThresholdCount(
                      e.target.value === '' ? '' : Math.max(1, Number(e.target.value))
                    )
                  }
                  className={controlClass({ mono: true })}
                />
              </div>

              <div className="space-y-1">
                <FieldLabel htmlFor={`${fieldId}-rate-window`} help="How long the rate must hold (for example 30 seconds).">Measurement Window (seconds)</FieldLabel>
                <input
                  id={`${fieldId}-rate-window`}
                  type="number"
                  min="1"
                  max="86400"
                  value={formWindowSeconds}
                  onChange={(e) =>
                    setFormWindowSeconds(
                      e.target.value === '' ? '' : Math.max(1, Number(e.target.value))
                    )
                  }
                  className={controlClass({ mono: true })}
                />
              </div>
            </div>
          </div>
        )}

        {/* Quiet-source options placed directly below Rule Type */}
        {isSilence && (
          <div className="p-3 bg-surface-hover/60 rounded-lg border border-line-subtle space-y-2" data-testid="silence-settings">
            <div className="flex items-center gap-2.5 text-[11px] font-medium text-fg-max">
              <span>Quiet Source Settings</span>
              <HelpTip topic="Quiet Source Settings">
                Checked about every 30 seconds. Fires once when a source sends nothing for the window, and not again
                until it has sent logs. After LogShed starts, and after a maintenance window covering the source ends,
                each source gets one full window before it counts as quiet.
              </HelpTip>
            </div>
            <div className="space-y-1">
              <FieldLabel
                htmlFor={`${fieldId}-silence-window`}
                help="Chatty sources such as routers suit a short window, devices that log a few times a day a long one."
              >
                No Logs For (minutes)
              </FieldLabel>
              <input
                id={`${fieldId}-silence-window`}
                type="number"
                min={SILENCE_MIN_MINUTES}
                max={SILENCE_MAX_MINUTES}
                value={silenceMinutes}
                onChange={(e) =>
                  setFormWindowSeconds(e.target.value === '' ? '' : Math.max(0, Math.round(Number(e.target.value))) * 60)
                }
                aria-invalid={silenceWindowInvalid || undefined}
                className={controlClass({ mono: true })}
              />
              <p className={`text-[11px] ${silenceWindowInvalid ? 'text-danger-400' : 'text-fg-muted'}`}>
                {SILENCE_MIN_MINUTES} minutes to 7 days ({SILENCE_MAX_MINUTES.toLocaleString()}).
              </p>
            </div>
            <Checkbox
              label={formNotify ? 'Tell me when logs arrive again' : 'Also record when logs arrive again'}
              checked={formNotifyRecovery}
              onChange={(e) => setFormNotifyRecovery(e.target.checked)}
            />
          </div>
        )}

        {/* Threshold options placed directly below Rule Type */}
        {formRuleType === 'threshold' && (
          <div className="p-3 bg-surface-hover/60 rounded-lg border border-line-subtle space-y-2">
            <div className="text-[11px] font-medium text-fg-max">
              Threshold Settings (Sliding Window)
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1">
                <FieldLabel htmlFor={`${fieldId}-threshold-count`} help="Fires when this many or more logs match within the window.">Threshold Count</FieldLabel>
                <input
                  id={`${fieldId}-threshold-count`}
                  type="number"
                  min="1"
                  max="10000"
                  value={formThresholdCount}
                  onChange={(e) =>
                    setFormThresholdCount(
                      e.target.value === '' ? '' : Math.max(1, Number(e.target.value))
                    )
                  }
                  className={controlClass({ mono: true })}
                />
              </div>

              <div className="space-y-1">
                <FieldLabel htmlFor={`${fieldId}-window`} help="A sliding window: only logs from the last this many seconds count.">Window Duration (seconds)</FieldLabel>
                <input
                  id={`${fieldId}-window`}
                  type="number"
                  min="1"
                  max="86400"
                  value={formWindowSeconds}
                  onChange={(e) =>
                    setFormWindowSeconds(
                      e.target.value === '' ? '' : Math.max(1, Number(e.target.value))
                    )
                  }
                  className={controlClass({ mono: true })}
                />
              </div>
            </div>
            <div className="space-y-1 pt-1">
              <FieldLabel
                id={`${fieldId}-group-by-label`}
                htmlFor={`${fieldId}-group-by`}
                help="When set, each host or app has its own count, window and cooldown, and notifications name which one fired."
              >
                Count matches
              </FieldLabel>
              <SelectDropdown
                variant="panel"
                fieldClassName={SELECT_FIELD_CLASS}
                id={`${fieldId}-group-by`}
                labelledBy={`${fieldId}-group-by-label`}
                label="Count matches"
                options={GROUP_BY_OPTIONS}
                value={formGroupBy}
                onChange={(v) => setFormGroupBy(v as AlertGroupBy | '')}
              />
            </div>
          </div>
        )}

        {/* Host & App Filters (Multi-Select) */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1">
            <div className="flex items-center gap-2.5">
              <span id={`${fieldId}-host-label`} className={LABEL_TEXT_CLASS}>{isSilence ? 'Hosts (Optional)' : 'Host Filter (Optional)'}</span>
              <HelpTip topic={isSilence ? 'Hosts' : 'Host Filter'}>
                {isSilence
                  ? 'Host aliases and Docker hosts by name or address (wildcards allowed), or an address in full.'
                  : 'Any one must match the host name or IP. Type a pattern such as 192.168.1.* or nas* to add it.'}
              </HelpTip>
            </div>
            <MultiSelectDropdown
              label="Host"
              placeholder={isSilence ? 'Every alias and Docker host' : 'All hosts'}
              options={availableHosts}
              selected={formFilterHosts}
              onChange={setFormFilterHosts}
              allowCustomInput={true}
              variant="form"
              labelledBy={`${fieldId}-host-label`}
              optionHint={(host) => (isSelfReported(host) ? 'self-reported' : undefined)}
            />
            {hostListTooLong ? (
              <span role="alert" className="text-[11px] text-danger-400 block">
                The host list is longer than {RULE_FILTER_MAX_LENGTH} characters. Remove some, or use a wildcard pattern.
              </span>
            ) : null}
            {formFilterHosts.filter(isSelfReported).map((host) => (
              <span key={host} data-testid="alert-rule-self-reported-host" className="text-[11px] text-warning-300 block">
                {host} is a name a device reported for itself, so another device could send it too. Make it the
                alias (in the log drawer) to be sure the rule watches that device.
              </span>
            ))}
          </div>

          <div className="space-y-1">
            <div className="flex items-center gap-2.5">
              <label className={LABEL_TEXT_CLASS}>{isSilence ? 'Apps (Optional)' : 'App Filter (Optional)'}</label>
              {isSilence && (
                <HelpTip topic="Apps">Exact names. With hosts, each app on each host; without, the app from any host.</HelpTip>
              )}
            </div>
            <MultiSelectDropdown
              label="Application"
              placeholder={isSilence ? 'Any app' : 'All applications'}
              options={availableApps}
              selected={formFilterApps}
              onChange={setFormFilterApps}
              allowCustomInput={true}
              variant="form"
            />
            {isSilence && formFilterApps.some((app) => /[*?]/.test(app)) && (
              <span role="alert" className="text-[11px] text-danger-400 block">An app name here cannot contain * or ?.</span>
            )}
          </div>
        </div>

        {isSilence && (
          <SilenceSourcesPanel
            request={{
              filter_app: formFilterApps.length > 0 ? formFilterApps.join(', ') : null,
              filter_host: hostPattern || null,
              window_seconds: formWindowSeconds === '' ? SILENCE_DEFAULT_SECONDS : Number(formWindowSeconds),
            }}
            disabled={hostListTooLong || silenceWindowInvalid || formFilterApps.some((app) => /[*?]/.test(app))}
          />
        )}

        {/* What a quiet-source rule has no use for: it matches no log */}
        {!isSilence && (<>
        {/* Severity Filter */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div className="space-y-1">
            <FieldLabel
              id={`${fieldId}-severity-label`}
              htmlFor={`${fieldId}-severity`}
              help="Only logs at this level or more severe are checked."
            >
              Severity Filter (Optional)
            </FieldLabel>
            <SelectDropdown
              variant="panel"
              fieldClassName={SELECT_FIELD_CLASS}
              id={`${fieldId}-severity`}
              labelledBy={`${fieldId}-severity-label`}
              label="Severity Filter (Optional)"
              options={SEVERITY_FILTER_OPTIONS}
              value={String(formFilterSeverity)}
              onChange={(v) => setFormFilterSeverity(v === '' ? '' : Number(v))}
            />
          </div>
        </div>

        {/* Match Pattern */}
        <div className="space-y-1">
          <FieldLabel
            htmlFor={`${fieldId}-pattern`}
            help={formIsRegex
              ? 'Searched in the log message as a case-insensitive regular expression. Write \\\\ for a backslash.'
              : 'Found anywhere in the log message as plain text, ignoring letter case. Every character means itself.'}
          >
            Match Pattern
          </FieldLabel>
          <input
            id={`${fieldId}-pattern`}
            type="text"
            value={formMatchPattern}
            onChange={(e) => setFormMatchPattern(e.target.value)}
            placeholder={formIsRegex ? 'e.g. Failed password|authentication failure' : 'e.g. Failed password'}
            className={controlClass({ mono: true })}
          />
          <Checkbox
            label="Match as a regular expression"
            checked={formIsRegex}
            onChange={(e) => changeIsRegex(e.target.checked)}
            className="pt-0.5"
          />
          {!formIsRegex && LOOKS_LIKE_REGEX.test(formMatchPattern) && (
            <p className="text-[11px] text-fg-muted" data-testid="alert-rule-regex-hint">
              This looks like a regular expression.{' '}
              <button
                type="button"
                onClick={() => changeIsRegex(true)}
                className="text-accent-400 hover:text-accent-300 underline cursor-pointer"
              >
                Match as a regular expression
              </button>
            </p>
          )}
          {referenceMessage && (
            <div className="space-y-1 pt-1" data-testid="alert-rule-log-reference">
              {/* A copy to select from (editing it changes nothing): a read-only box cannot be
                  selected from with the keyboard in Chromium */}
              <TextArea
                key={referenceMessage}
                label="From log"
                defaultValue={referenceMessage}
                rows={2}
                mono
                ref={selection.boxRef}
                onSelect={selection.onSelect}
                help="Select the part of the line to match, then use it as the pattern. Editing this copy changes nothing."
              />
              <Button
                size="sm"
                icon={<TextSelect className="w-3 h-3 text-accent-400" aria-hidden="true" />}
                disabled={!selection.canUse}
                onClick={() => {
                  const next = selection.use();
                  setFormMatchPattern(next.pattern);
                  setFormIsRegex(next.isRegex);
                }}
              >
                Use selection as pattern
              </Button>
              {selection.problem && <p className="text-[11px] text-danger-400">{selection.problem}</p>}
            </div>
          )}
        </div>

        <RulePreviewPanel
          request={{
            filter_app: formFilterApps.length > 0 ? formFilterApps.join(', ') : null,
            filter_host: hostPattern || null,
            filter_severity: formFilterSeverity === '' ? null : Number(formFilterSeverity),
            match_pattern: formMatchPattern.trim() ? formMatchPattern.trim() : null,
            is_regex: formIsRegex,
          }}
          run={previewAlertRule}
          verb="matched"
          scope={formFilterSeverity === '' ? undefined : moreSevereLabel(Number(formFilterSeverity))}
          note={
            formRuleType === 'threshold' && formGroupBy
              ? `Counts single logs across all matching sources: the ${GROUP_BY_PREVIEW_LABELS[formGroupBy]} threshold, cooldown and maintenance windows are not applied, so the rule fires less often than this.`
              : 'Counts single logs: the threshold, cooldown and maintenance windows are not applied, so a threshold or rate rule fires less often than this.'
          }
          disabled={hostListTooLong}
        />

        {/* Cooldown */}
        <div className="space-y-1">
          <FieldLabel
            htmlFor={`${fieldId}-cooldown`}
            help="After the alert fires, repeat notifications are held back for this long."
          >
            Cooldown Flap Dampening (seconds)
          </FieldLabel>
          <input
            id={`${fieldId}-cooldown`}
            type="number"
            min="0"
            max="86400"
            value={formCooldownSeconds}
            onChange={(e) =>
              setFormCooldownSeconds(
                e.target.value === '' ? '' : Math.max(0, Number(e.target.value))
              )
            }
            className={controlClass({ mono: true })}
          />
        </div>
        </>)}

        {/* AI Enrichment & Enable */}
        <div className="pt-2 space-y-2">
          {!isSilence && (<>
          <div className="flex items-center gap-1.5">
            <label className={`flex items-center gap-2.5 ${isEnrichmentDisabled ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'}`}>
              <input
                type="checkbox"
                checked={formAiEnrichment}
                disabled={isEnrichmentDisabled}
                onChange={(e) => setFormAiEnrichment(e.target.checked)}
                className={CHECKBOX_CLASS}
              />
              <span className="text-fg font-medium flex items-center gap-2.5">
                <Sparkles className="w-3.5 h-3.5 text-highlight-400" />
                <span>AI Root-Cause Incident Enrichment</span>
              </span>
            </label>
            <HelpTip topic="AI Root-Cause Incident Enrichment">
              When the alert fires, its logs are redacted and sent to your AI provider, and the root cause and fix it
              suggests are added to the notification.
            </HelpTip>
          </div>

          {isEnrichmentDisabled && (
            <div className="ml-6 p-2.5 bg-warning-950/40 border border-warning-800/60 rounded-lg flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-warning-300">
              <span>Needs an AI provider, set in Settings.</span>
              <button
                type="button"
                onClick={handleGoToSettings}
                className="text-accent-400 hover:text-accent-300 underline font-medium shrink-0 cursor-pointer inline-flex items-center gap-1 text-[11px] self-start sm:self-auto"
              >
                <span>Configure in Settings</span>
                <ExternalLink className="w-3 h-3" />
              </button>
            </div>
          )}

          {!isAiConfigured && ruleToEdit?.ai_enrichment && (
            <div className="ml-6 p-2.5 bg-warning-950/40 border border-warning-800/60 rounded-lg flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs text-warning-300">
              <span>AI provider is disabled or not configured. This rule will not be enriched until an AI provider is enabled in Settings.</span>
              <button
                type="button"
                onClick={handleGoToSettings}
                className="text-accent-400 hover:text-accent-300 underline font-medium shrink-0 cursor-pointer inline-flex items-center gap-1 text-[11px] self-start sm:self-auto"
              >
                <span>Configure in Settings</span>
                <ExternalLink className="w-3 h-3" />
              </button>
            </div>
          )}

          </>)}

          <label className="flex items-center gap-2.5 cursor-pointer pt-1">
            <input
              type="checkbox"
              checked={formIsEnabled}
              onChange={(e) => setFormIsEnabled(e.target.checked)}
              className={CHECKBOX_CLASS}
            />
            <span className="text-fg font-medium">Enable Alert Rule</span>
          </label>
        </div>

        <div className="pt-4 border-t border-line flex flex-wrap items-center justify-end gap-2">
          {ruleToEdit && (
            <Button
              size="sm"
              onClick={handleResetCounter}
              disabled={isResetting || currentCount === 0}
              icon={<RotateCcw className={`w-3.5 h-3.5 ${isResetting ? 'animate-spin' : ''}`} />}
              className="mr-auto"
              title="Set the count of firings back to 0 (Last triggered stays)"
            >
              Reset counter to 0 ({currentCount.toLocaleString()})
            </Button>
          )}
          {resetError && (
            <p role="alert" className="order-last basis-full text-right text-xs text-danger-300">
              {resetError}
            </p>
          )}
          <button
            type="button"
            onClick={handleCloseAttempt}
            className={buttonClass('secondary', 'md')}
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={isSubmitting || hostListTooLong}
            className={buttonClass('primary', 'md')}
          >
            {isSubmitting ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : null}
            <span>{ruleToEdit ? 'Update Rule' : 'Create Rule'}</span>
          </button>
        </div>
      </form>

      <UnsavedChangesModal
        isOpen={showDiscardConfirm}
        onKeepEditing={() => setShowDiscardConfirm(false)}
        onDiscard={() => {
          setShowDiscardConfirm(false);
          onClose();
        }}
      />
    </Modal>
  );
};

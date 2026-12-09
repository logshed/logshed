import React, { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ExternalLink, RotateCcw } from 'lucide-react';
import { SeverityRule } from '../../types.ts';
import {
  createSeverityRule,
  previewSeverityRule,
  resetSeverityRuleCounter,
  updateSeverityRule,
} from '../../api/severityRules.ts';
import { Modal } from '../common/Modal.tsx';
import { MultiSelectDropdown } from '../common/MultiSelectDropdown.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { UnsavedChangesModal } from '../common/UnsavedChangesModal.tsx';
import { SEVERITIES } from '../common/SeverityBadge.tsx';
import { severityName } from '../../utils/severityLabels.ts';
import { MESSAGE_PATTERN_MAX_LENGTH, NAME_MAX_LENGTH, RULE_FILTER_MAX_LENGTH } from '../../utils/fieldLimits.ts';
import { joinPatternList, splitPatternList } from '../../utils/patternList.ts';
import { buttonClass } from '../common/Button.tsx';
import { CHECKBOX_CLASS, controlClass, LABEL_TEXT_CLASS, SELECT_FIELD_CLASS } from '../common/Field.tsx';
import { HelpTip } from '../common/HelpTip.tsx';
import { Tooltip } from '../common/Tooltip.tsx';
import { RulePreviewPanel } from './RulePreviewPanel.tsx';

const LEVEL_OPTIONS: SelectOption[] = SEVERITIES.map((s) => ({ value: String(s.value), label: severityName(s.value) }));
const SENT_OPTIONS: SelectOption[] = [{ value: '', label: 'Any severity' }, ...LEVEL_OPTIONS];

const DEFAULT_NEW_SEVERITY = 6;

interface SeverityRuleModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: (rule: SeverityRule) => void;
  availableSources?: string[];
  availableApps?: string[];
  ruleToEdit?: SeverityRule | null;
}

interface FormState {
  name: string;
  messagePattern: string;
  isRegex: boolean;
  sources: string[];
  apps: string[];
  sentSeverity: number | null;
  newSeverity: number;
  isEnabled: boolean;
}

function initialForm(rule: SeverityRule | null): FormState {
  if (!rule) {
    return {
      name: '', messagePattern: '', isRegex: false, sources: [], apps: [],
      sentSeverity: null, newSeverity: DEFAULT_NEW_SEVERITY, isEnabled: true,
    };
  }
  return {
    name: rule.name,
    messagePattern: rule.message_pattern === '*' ? '' : rule.message_pattern,
    isRegex: rule.is_regex,
    sources: splitPatternList(rule.source_pattern),
    apps: splitPatternList(rule.app_pattern),
    sentSeverity: rule.sent_severity ?? null,
    newSeverity: rule.new_severity,
    isEnabled: rule.is_enabled,
  };
}

/** Create or edit a severity rule: which lines (host, app, text, severity sent) and the severity they get. */
export const SeverityRuleModal: React.FC<SeverityRuleModalProps> = ({
  isOpen,
  onClose,
  onSuccess,
  availableSources = [],
  availableApps = [],
  ruleToEdit = null,
}) => {
  const [form, setForm] = useState<FormState>(() => initialForm(ruleToEdit));
  const [currentCount, setCurrentCount] = useState<number>(0);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [isResetting, setIsResetting] = useState<boolean>(false);
  const [showDiscardConfirm, setShowDiscardConfirm] = useState<boolean>(false);
  const openedFor = useRef<string>('');

  // Fill the form when it opens or the rule changes, before it is first shown
  const targetKey = ruleToEdit ? `rule:${ruleToEdit.id}` : 'create';
  useLayoutEffect(() => {
    if (!isOpen) {
      openedFor.current = '';
      setShowDiscardConfirm(false);
      return;
    }
    if (openedFor.current === targetKey) return;
    openedFor.current = targetKey;
    setForm(initialForm(ruleToEdit));
    setCurrentCount(ruleToEdit?.changed_count ?? 0);
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fills the form on open or for another rule (targetKey stands for it), not on each new prop object
  }, [isOpen, targetKey]);

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm((prev) => ({ ...prev, [key]: value }));

  const sourcePattern = joinPatternList(form.sources);
  const appPattern = joinPatternList(form.apps);
  const sourceListTooLong = sourcePattern.length > RULE_FILTER_MAX_LENGTH;
  const appListTooLong = appPattern.length > RULE_FILTER_MAX_LENGTH;
  const messagePattern = form.messagePattern.trim() || '*';
  const hasCriteria = Boolean(sourcePattern || appPattern || messagePattern !== '*' || form.sentSeverity !== null);
  const sameSeverity = form.sentSeverity !== null && form.sentSeverity === form.newSeverity;
  const canSave = hasCriteria && !sameSeverity && !sourceListTooLong && !appListTooLong && !isSubmitting;

  const isDirty = useMemo(() => {
    if (!isOpen) return false;
    const start = initialForm(ruleToEdit);
    return (
      form.name !== start.name ||
      form.messagePattern !== start.messagePattern ||
      form.isRegex !== start.isRegex ||
      sourcePattern !== joinPatternList(start.sources) ||
      appPattern !== joinPatternList(start.apps) ||
      form.sentSeverity !== start.sentSeverity ||
      form.newSeverity !== start.newSeverity ||
      form.isEnabled !== start.isEnabled
    );
  }, [isOpen, ruleToEdit, form, sourcePattern, appPattern]);

  const handleCloseAttempt = () => {
    if (showDiscardConfirm) return;
    if (isDirty) setShowDiscardConfirm(true);
    else onClose();
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSave) return;
    const body = {
      name: form.name.trim(),
      message_pattern: messagePattern,
      is_regex: form.isRegex,
      sent_severity: form.sentSeverity,
      new_severity: form.newSeverity,
      is_enabled: form.isEnabled,
    };
    try {
      setIsSubmitting(true);
      setError(null);
      const saved = ruleToEdit
        ? await updateSeverityRule(ruleToEdit.id, { ...body, source_pattern: sourcePattern || null, app_pattern: appPattern || null })
        : await createSeverityRule({ ...body, source_pattern: sourcePattern || undefined, app_pattern: appPattern || undefined });
      onSuccess?.(saved);
      onClose();
    } catch (err: any) {
      setError(err.message || (ruleToEdit ? 'Failed to update the severity rule.' : 'Failed to create the severity rule.'));
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleResetCounter = async () => {
    if (!ruleToEdit) return;
    try {
      setIsResetting(true);
      const updated = await resetSeverityRuleCounter(ruleToEdit.id);
      setCurrentCount(0);
      onSuccess?.(updated);
    } catch (err: any) {
      setError(err.message || 'Failed to reset the counter.');
    } finally {
      setIsResetting(false);
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleCloseAttempt}
      title={ruleToEdit ? 'Edit Severity Rule' : 'Create Severity Rule'}
      maxWidth="max-w-2xl"
    >
      <form onSubmit={handleSubmit} className="space-y-4 text-xs font-sans">
        <div>
          <div className="flex items-center justify-between mb-1">
            <label htmlFor="severity-rule-name" className={LABEL_TEXT_CLASS}>
              Rule Name <span className="text-fg-muted font-normal text-[11px]">(Optional)</span>
            </label>
            <a
              href="https://github.com/logshed/logshed/blob/main/docs/RULES_GUIDE.md#severity-rules"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-[10px] text-accent-400 hover:underline"
            >
              <span>Rule Guide &amp; Examples</span>
              <ExternalLink className="w-2.5 h-2.5" />
            </a>
          </div>
          <input
            id="severity-rule-name"
            type="text"
            value={form.name}
            onChange={(e) => set('name', e.target.value)}
            placeholder="e.g. UPS self test is not an alert"
            maxLength={NAME_MAX_LENGTH}
            autoFocus
            className={controlClass()}
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <div className="flex items-center gap-2.5 mb-1">
              <span id="severity-host-label" className={LABEL_TEXT_CLASS}>Hosts or IPs (Optional)</span>
              <HelpTip topic="Hosts or IPs">Any one must match the alias or IP. Type a pattern such as router* to add it.</HelpTip>
            </div>
            <MultiSelectDropdown
              label="Host"
              placeholder="Any host or IP"
              options={availableSources}
              selected={form.sources}
              onChange={(next) => set('sources', next)}
              allowCustomInput={true}
              variant="form"
              labelledBy="severity-host-label"
            />
            {sourceListTooLong && (
              <span role="alert" className="text-[11px] text-danger-400 mt-1 block">
                The host list is longer than {RULE_FILTER_MAX_LENGTH} characters. Remove some, or use a wildcard pattern.
              </span>
            )}
          </div>
          <div>
            <div className="flex items-center gap-2.5 mb-1">
              <span id="severity-app-label" className={LABEL_TEXT_CLASS}>Apps or Containers (Optional)</span>
              <HelpTip topic="Apps or Containers">Any one must match. Type a pattern such as apcupsd* to add it.</HelpTip>
            </div>
            <MultiSelectDropdown
              label="App"
              placeholder="Any app or container"
              options={availableApps}
              selected={form.apps}
              onChange={(next) => set('apps', next)}
              allowCustomInput={true}
              variant="form"
              labelledBy="severity-app-label"
            />
            {appListTooLong && (
              <span role="alert" className="text-[11px] text-danger-400 mt-1 block">
                The app list is longer than {RULE_FILTER_MAX_LENGTH} characters. Remove some, or use a wildcard pattern.
              </span>
            )}
          </div>
        </div>

        <div>
          <div className="flex items-center gap-2.5 mb-1">
            <label htmlFor="severity-message-pattern" className={LABEL_TEXT_CLASS}>
              Message Pattern <span className="text-fg-muted font-normal text-[11px]">(Optional)</span>
            </label>
            <HelpTip topic="Message Pattern">
              Case-insensitive text the message must contain. Leave empty to match every line from the hosts and apps above.
            </HelpTip>
          </div>
          <input
            id="severity-message-pattern"
            type="text"
            value={form.messagePattern}
            onChange={(e) => set('messagePattern', e.target.value)}
            placeholder="e.g. Self Test completed"
            maxLength={MESSAGE_PATTERN_MAX_LENGTH}
            className={controlClass({ mono: true })}
          />
          <div className="flex items-center gap-2 mt-2">
            <input
              type="checkbox"
              id="severity-is-regex"
              checked={form.isRegex}
              onChange={(e) => set('isRegex', e.target.checked)}
              className={CHECKBOX_CLASS}
            />
            <label htmlFor="severity-is-regex" className="text-fg-soft cursor-pointer">
              Interpret message pattern as Regular Expression
            </label>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <div className="flex items-center gap-2.5 mb-1">
              <span id="severity-sent-label" className={LABEL_TEXT_CLASS}>Only When Sent As (Optional)</span>
              <HelpTip topic="Only When Sent As">
                Match only lines that arrive with this severity, for example a router that sends its plugin messages as Error.
              </HelpTip>
            </div>
            <SelectDropdown
              variant="panel"
              fieldClassName={`${SELECT_FIELD_CLASS} font-mono`}
              id="severity-sent-select"
              labelledBy="severity-sent-label"
              label="Only When Sent As"
              options={SENT_OPTIONS}
              value={form.sentSeverity === null ? '' : String(form.sentSeverity)}
              onChange={(v) => set('sentSeverity', v === '' ? null : Number(v))}
            />
          </div>
          <div>
            <div className="flex items-center gap-2.5 mb-1">
              <span id="severity-new-label" className={LABEL_TEXT_CLASS}>
                Store As <span className="text-danger-400">*</span>
              </span>
              <HelpTip topic="Store As">
                The severity matching lines are stored and shown with. Alert and drop rules see this severity.
              </HelpTip>
            </div>
            <SelectDropdown
              variant="panel"
              fieldClassName={`${SELECT_FIELD_CLASS} font-mono`}
              id="severity-new-select"
              labelledBy="severity-new-label"
              label="Store As"
              options={LEVEL_OPTIONS}
              value={String(form.newSeverity)}
              onChange={(v) => set('newSeverity', Number(v))}
            />
          </div>
        </div>

        {sameSeverity && (
          <p role="alert" className="text-[11px] text-danger-400">
            Only When Sent As and Store As are the same severity, so the rule would change nothing.
          </p>
        )}
        {!hasCriteria && (
          <p className="text-[11px] text-fg-muted">
            Choose a host, an app, a message pattern or a severity sent, so the rule does not change every line.
          </p>
        )}

        <div className="flex items-center gap-2">
          <input
            type="checkbox"
            id="severity-is-enabled"
            checked={form.isEnabled}
            onChange={(e) => set('isEnabled', e.target.checked)}
            className={CHECKBOX_CLASS}
          />
          <label htmlFor="severity-is-enabled" className="text-fg-soft cursor-pointer">
            {ruleToEdit ? 'Rule active' : 'Rule enabled immediately upon creation'}
          </label>
        </div>

        <RulePreviewPanel
          request={{
            message_pattern: messagePattern,
            is_regex: form.isRegex,
            source_pattern: sourcePattern || undefined,
            app_pattern: appPattern || undefined,
            sent_severity: form.sentSeverity,
          }}
          run={previewSeverityRule}
          verb="matched"
          note="Stored logs are checked with the severity they were stored with. The rule changes only lines that arrive after it is saved."
          disabled={!hasCriteria || sourceListTooLong || appListTooLong}
        />

        {error && (
          <div role="alert" className="p-2 rounded border text-xs bg-danger-950/40 border-danger-800/60 text-danger-300">
            {error}
          </div>
        )}

        <div className="flex items-center justify-between gap-2 pt-2 border-t border-line-subtle">
          {ruleToEdit ? (
            <Tooltip content="Reset the changed-lines counter to 0">
              <button
                type="button"
                onClick={handleResetCounter}
                disabled={isResetting || currentCount === 0}
                aria-label="Reset counter to 0"
                className={buttonClass('secondary', 'md')}
              >
                <RotateCcw className={`w-3.5 h-3.5 ${isResetting ? 'animate-spin' : ''}`} />
                <span>Reset counter to 0 ({currentCount.toLocaleString()})</span>
              </button>
            </Tooltip>
          ) : (
            <div />
          )}
          <div className="flex items-center gap-2">
            <button type="button" onClick={handleCloseAttempt} className={buttonClass('ghost', 'md')}>
              Cancel
            </button>
            <button type="submit" disabled={!canSave} className={buttonClass('primary', 'md')}>
              {isSubmitting ? (ruleToEdit ? 'Saving...' : 'Creating...') : ruleToEdit ? 'Save Changes' : 'Create Rule'}
            </button>
          </div>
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

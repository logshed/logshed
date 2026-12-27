import React, { useState, useEffect, useLayoutEffect, useMemo } from 'react';
import { ExternalLink, Play, RotateCcw, TextSelect } from 'lucide-react';
import { DropRule, NewerPattern } from '../../types.ts';
import { createDropRule, updateDropRule, resetDropRuleCounter, testDropRule, previewDropRule } from '../../api/dropRules.ts';
import { templateToDropRule } from '../../api/patterns.ts';
import { fetchAliases } from '../../api/aliases.ts';
import { Modal } from '../common/Modal.tsx';
import { MultiSelectDropdown } from '../common/MultiSelectDropdown.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { UnsavedChangesModal } from '../common/UnsavedChangesModal.tsx';
import { ConfirmDialog } from '../common/ConfirmDialog.tsx';
import { lessSevereLabel } from '../../utils/severityLabels.ts';
import { MESSAGE_PATTERN_MAX_LENGTH, NAME_MAX_LENGTH, RULE_FILTER_MAX_LENGTH } from '../../utils/fieldLimits.ts';
import { joinPatternList, splitPatternList } from '../../utils/patternList.ts';
import { Button } from '../common/Button.tsx';
import { Checkbox, LABEL_TEXT_CLASS, SELECT_FIELD_CLASS, TextArea, TextField } from '../common/Field.tsx';
import { HelpTip } from '../common/HelpTip.tsx';
import { NewerPatternNote } from './NewerPatternNote.tsx';
import { RulePreviewPanel } from './RulePreviewPanel.tsx';
import { dropPatternFromSelection, useSelectionPattern } from '../../utils/selectionPattern.ts';
import { Tooltip } from '../common/Tooltip.tsx';
import { Badge } from '../common/Badge.tsx';
import { TemplateText } from '../logs/TemplateText.tsx';

const SEVERITY_RANGE_OPTIONS: SelectOption[] = [
  { value: '', label: 'Any severity' },
  ...[7, 6, 5, 4, 3].map((level) => ({ value: String(level), label: lessSevereLabel(level) })),
];

const SAMPLE_SEVERITY_OPTIONS: SelectOption[] = [
  { value: '', label: 'Unspecified' },
  ...['Debug', 'Info', 'Notice', 'Warning', 'Error', 'Critical', 'Alert', 'Emergency'].map((name, i) => ({
    value: String(7 - i),
    label: `${name} (${7 - i})`,
  })),
];


interface CreateDropRuleModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: (rule: DropRule) => void;
  initialSource?: string;
  initialApp?: string;
  initialMessage?: string;
  /** The tester's Sample Log Message, when it differs from the pattern (the whole stored line) */
  initialSample?: string;
  initialName?: string;
  /** The initial message pattern is a regular expression (a rule made from a pattern) */
  initialIsRegex?: boolean;
  /** The log pattern the initial regular expression was made from, shown instead of the expression */
  initialPatternTemplate?: string | null;
  /** Logs the pattern the rule is made from counted in the last 24 hours, shown beside the stored-log check */
  patternCount24h?: number | null;
  availableSources?: string[];
  availableApps?: string[];
  ruleToEdit?: DropRule | null;
  /**
   * The pattern new logs count in, when the rule or pattern the dialog opened from is an old one: a line
   * under the pattern says why, and a rule being edited is filled in from it (saved only on Save Changes).
   */
  newerPattern?: NewerPattern | null;
}

/** Which logs a rule with no message pattern drops, as words: "from nas or pve, from the app nginx". */
export function everyLogScope(hosts: string[], apps: string[], severityThreshold: number | null): string {
  const parts: string[] = [];
  if (hosts.length) parts.push(`from ${hosts.length > 1 ? 'the hosts' : 'the host'} ${hosts.join(', ')}`);
  if (apps.length) parts.push(`${hosts.length ? 'and ' : ''}from ${apps.length > 1 ? 'the apps' : 'the app'} ${apps.join(', ')}`);
  if (severityThreshold !== null) parts.push(`at ${lessSevereLabel(severityThreshold)}`);
  return parts.length ? parts.join(' ') : 'from every source';
}

export const CreateDropRuleModal: React.FC<CreateDropRuleModalProps> = ({
  isOpen,
  onClose,
  onSuccess,
  initialSource = '',
  initialApp = '',
  initialMessage = '',
  initialSample,
  initialName = '',
  initialIsRegex = false,
  initialPatternTemplate = null,
  patternCount24h = null,
  availableSources = [],
  availableApps = [],
  ruleToEdit = null,
  newerPattern = null,
}) => {
  // The message pattern the dialog opens with for a rule being edited: the rule's own, or the newer pattern's
  const editStart = useMemo(() => {
    if (!ruleToEdit) return null;
    if (!newerPattern) {
      return { message: ruleToEdit.message_pattern || '', isRegex: ruleToEdit.is_regex || false, template: ruleToEdit.pattern_template ?? null };
    }
    const made = templateToDropRule(newerPattern.template, newerPattern.sample_message);
    return { message: made.pattern, isRegex: made.isRegex, template: made.isRegex ? newerPattern.template : null };
  }, [ruleToEdit, newerPattern]);

  const [ruleName, setRuleName] = useState<string>('');
  const [messagePattern, setMessagePattern] = useState<string>('');
  const [isRegex, setIsRegex] = useState<boolean>(false);
  // The log pattern a rule made from a pattern keeps, and the expression it was made into: the rule
  // keeps the pattern while its expression is still that one
  const [patternTemplate, setPatternTemplate] = useState<string | null>(null);
  const [templateExpression, setTemplateExpression] = useState<string>('');
  const [editingExpression, setEditingExpression] = useState<boolean>(false);
  const [showRegex, setShowRegex] = useState<boolean>(false);
  const [sources, setSources] = useState<string[]>([]);
  const [apps, setApps] = useState<string[]>([]);
  const [severityThreshold, setSeverityThreshold] = useState<number | null>(null);
  const [isEnabled, setIsEnabled] = useState<boolean>(true);
  const [currentCount, setCurrentCount] = useState<number>(0);
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [isResetting, setIsResetting] = useState<boolean>(false);
  const [showEveryLogConfirm, setShowEveryLogConfirm] = useState<boolean>(false);
  const [showDiscardConfirm, setShowDiscardConfirm] = useState<boolean>(false);

  // Interactive tester states
  const [sampleMessage, setSampleMessage] = useState<string>('');
  const [sampleSource, setSampleSource] = useState<string>('');
  const [sampleApp, setSampleApp] = useState<string>('');
  const [sampleSeverity, setSampleSeverity] = useState<string>('');
  const [testResult, setTestResult] = useState<{ matched?: boolean; error?: string | null } | null>(null);
  const [isTesting, setIsTesting] = useState<boolean>(false);
  const selection = useSelectionPattern(dropPatternFromSelection, isRegex);
  // Ticking or unticking the regex box rewrites a pattern still as the selection put it in
  const changeIsRegex = (next: boolean) => {
    const rewritten = selection.toggled(messagePattern, next);
    if (rewritten !== null) setMessagePattern(rewritten);
    setIsRegex(next);
  };

  // Syslog host aliases (lowercased keys both ways), so the host list can show which IP is which alias
  const [hostAliases, setHostAliases] = useState<{ ipByAlias: Map<string, string>; aliasByIp: Map<string, string> }>(
    () => ({ ipByAlias: new Map(), aliasByIp: new Map() })
  );

  useEffect(() => {
    if (!isOpen) return;
    let cancelled = false;
    fetchAliases()
      .then((list) => {
        if (cancelled) return;
        const ipByAlias = new Map<string, string>();
        const aliasByIp = new Map<string, string>();
        for (const host of list) {
          if (!host.alias || host.addresses.length === 0) continue;
          ipByAlias.set(host.alias.trim().toLowerCase(), host.addresses.map((a) => a.ip).join(', '));
          for (const a of host.addresses) aliasByIp.set(a.ip.trim().toLowerCase(), host.alias);
        }
        setHostAliases({ ipByAlias, aliasByIp });
      })
      .catch(() => {
        // Without the aliases the list simply shows no IP hints
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen]);

  const hostHint = (option: string): string | undefined => {
    const key = option.trim().toLowerCase();
    const ip = hostAliases.ipByAlias.get(key);
    if (ip) return ip;
    const alias = hostAliases.aliasByIp.get(key);
    return alias ? `alias ${alias}` : undefined;
  };

  const prevIsOpenRef = React.useRef<boolean>(false);
  // Edit expression and Revert to log pattern each remove the button pressed, so focus moves to what replaces it
  const expressionBoxRef = React.useRef<HTMLInputElement>(null);
  const editExpressionRef = React.useRef<HTMLButtonElement>(null);
  const focusAfterSwapRef = React.useRef<'expression' | 'edit' | null>(null);
  const prevTargetKeyRef = React.useRef<string>('');

  const currentTargetKey = ruleToEdit
    ? `rule:${ruleToEdit.id}:${newerPattern?.template ?? ''}`
    : `create:${initialSource}:${initialApp}:${initialMessage}:${initialSample ?? ''}:${initialName}:${initialIsRegex}:${initialPatternTemplate ?? ''}`;

  // Initialize form state only on open or when target rule / initial values change. A layout effect,
  // so the form is filled before it is first shown and nothing typed at once is overwritten.
  useLayoutEffect(() => {
    const wasOpen = prevIsOpenRef.current;
    prevIsOpenRef.current = isOpen;
    const targetChanged = prevTargetKeyRef.current !== currentTargetKey;

    if (isOpen && (!wasOpen || targetChanged)) {
      prevTargetKeyRef.current = currentTargetKey;
      selection.reset();
      setTestResult(null);
      setEditingExpression(false);
      setShowRegex(false);
      if (ruleToEdit && editStart) {
        setPatternTemplate(editStart.template);
        setTemplateExpression(editStart.message);
        setRuleName(ruleToEdit.name || ruleToEdit.app_pattern || ruleToEdit.source_pattern || '');
        setMessagePattern(editStart.message);
        setIsRegex(editStart.isRegex);
        setSeverityThreshold(ruleToEdit.severity_threshold ?? null);
        setIsEnabled(ruleToEdit.is_enabled);
        setCurrentCount(ruleToEdit.dropped_count || 0);

        const editSources = splitPatternList(ruleToEdit.source_pattern);
        const editApps = splitPatternList(ruleToEdit.app_pattern);
        setSources(editSources);
        setApps(editApps);

        // A rule made from a pattern starts from its pattern, which its own expression matches. A
        // JSON line's expression matches the message inside its quotes, so the pattern goes in a JSON line.
        setSampleMessage(
          newerPattern?.sample_message ||
            (editStart.template
              ? editStart.message.startsWith('"')
                ? JSON.stringify({ msg: editStart.template })
                : editStart.template
              : editStart.message)
        );
        setSampleSource(editSources[0] || '');
        setSampleApp(editApps[0] || '');
        setSampleSeverity(ruleToEdit.severity_threshold != null ? String(ruleToEdit.severity_threshold) : '');
      } else {
        setRuleName(initialName || (initialApp ? `Drop ${initialApp} Chatter` : (initialSource ? `Drop ${initialSource}` : '')));
        setMessagePattern(initialMessage);
        setIsRegex(initialIsRegex);
        setPatternTemplate(initialIsRegex && initialPatternTemplate ? initialPatternTemplate : null);
        setTemplateExpression(initialMessage);
        setSeverityThreshold(null);
        setIsEnabled(true);
        setCurrentCount(0);

        setSources(splitPatternList(initialSource));
        setApps(splitPatternList(initialApp));

        setSampleMessage(initialSample ?? initialMessage);
        setSampleSource(initialSource);
        setSampleApp(initialApp);
        setSampleSeverity('');
      }
    } else if (!isOpen) {
      prevTargetKeyRef.current = '';
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fills the form on open or a new target (currentTargetKey stands for the rule and initial values), not on each new prop object, which would undo the user's edits
  }, [isOpen, currentTargetKey]);

  useEffect(() => {
    if (!isOpen) {
      setShowDiscardConfirm(false);
    }
  }, [isOpen]);

  const sourcePattern = joinPatternList(sources);
  const appPattern = joinPatternList(apps);
  const sourceListTooLong = sourcePattern.length > RULE_FILTER_MAX_LENGTH;
  const appListTooLong = appPattern.length > RULE_FILTER_MAX_LENGTH;

  const isDirty = useMemo(() => {
    if (!isOpen) return false;
    if (ruleToEdit && editStart) {
      const initialRuleName = ruleToEdit.name || ruleToEdit.app_pattern || ruleToEdit.source_pattern || '';
      return (
        ruleName !== initialRuleName ||
        messagePattern !== editStart.message ||
        isRegex !== editStart.isRegex ||
        sourcePattern !== joinPatternList(splitPatternList(ruleToEdit.source_pattern)) ||
        appPattern !== joinPatternList(splitPatternList(ruleToEdit.app_pattern)) ||
        severityThreshold !== (ruleToEdit.severity_threshold ?? null) ||
        isEnabled !== ruleToEdit.is_enabled
      );
    } else {
      const defaultName = initialName || (initialApp ? `Drop ${initialApp} Chatter` : (initialSource ? `Drop ${initialSource}` : ''));
      return (
        ruleName !== defaultName ||
        messagePattern !== (initialMessage || '') ||
        isRegex !== initialIsRegex ||
        sourcePattern !== joinPatternList(splitPatternList(initialSource)) ||
        appPattern !== joinPatternList(splitPatternList(initialApp)) ||
        severityThreshold !== null ||
        isEnabled !== true
      );
    }
  }, [
    isOpen,
    ruleToEdit,
    editStart,
    initialName,
    initialApp,
    initialSource,
    initialMessage,
    initialIsRegex,
    ruleName,
    messagePattern,
    isRegex,
    sourcePattern,
    appPattern,
    severityThreshold,
    isEnabled,
  ]);

  const handleCloseAttempt = () => {
    if (showDiscardConfirm) return;
    if (isDirty) {
      setShowDiscardConfirm(true);
    } else {
      onClose();
    }
  };

  const hasFilterCriteria = Boolean(
    messagePattern.trim() || sourcePattern || appPattern || severityThreshold !== null
  );

  const handleTestPattern = async () => {
    if (!hasFilterCriteria || !sampleMessage.trim()) return;
    try {
      setIsTesting(true);
      setTestResult(null);
      const res = await testDropRule({
        message_pattern: messagePattern.trim() || '*',
        is_regex: isRegex,
        source_pattern: sourcePattern || undefined,
        app_pattern: appPattern || undefined,
        severity_threshold: severityThreshold,
        sample_message: sampleMessage,
        sample_source: sampleSource.trim() || undefined,
        sample_app: sampleApp.trim() || undefined,
        sample_severity: sampleSeverity !== '' ? Number(sampleSeverity) : undefined,
      });
      setTestResult(res);
    } catch (err: any) {
      setTestResult({ error: err.message || 'Test evaluation failed.' });
    } finally {
      setIsTesting(false);
    }
  };

  const handleResetInModal = async () => {
    if (!ruleToEdit) return;
    try {
      setIsResetting(true);
      const updated = await resetDropRuleCounter(ruleToEdit.id);
      setCurrentCount(0);
      onSuccess?.(updated);
    } catch (err: any) {
      setTestResult({ error: err.message || 'Failed to reset counter.' });
    } finally {
      setIsResetting(false);
    }
  };

  // A rule with no message pattern matches every message: saving one asks first, unless the rule
  // being edited already had none
  const matchesEveryMessage = (messagePattern.trim() || '*') === '*' && !isRegex;
  const needsEveryLogConfirm = matchesEveryMessage && (!ruleToEdit || (ruleToEdit.message_pattern || '*') !== '*');

  // Edits that leave the expression as it was made keep the log pattern; any other expression drops it
  const keepsTemplate = patternTemplate !== null && isRegex && messagePattern.trim() === templateExpression.trim();
  const showLogPattern = keepsTemplate && !editingExpression;
  useEffect(() => {
    const target = focusAfterSwapRef.current;
    focusAfterSwapRef.current = null;
    if (target === 'expression') expressionBoxRef.current?.focus();
    else if (target === 'edit') editExpressionRef.current?.focus();
  }, [showLogPattern]);

  const revertToLogPattern = () => {
    setMessagePattern(templateExpression);
    setIsRegex(true);
    focusAfterSwapRef.current = 'edit';
    setEditingExpression(false);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ruleName.trim()) {
      setTestResult({ error: 'Rule name is required.' });
      return;
    }
    if (!hasFilterCriteria || sourceListTooLong || appListTooLong) return;
    if (needsEveryLogConfirm) {
      setShowEveryLogConfirm(true);
      return;
    }
    await saveRule();
  };

  const saveRule = async () => {
    const effectivePattern = messagePattern.trim() || '*';
    try {
      setIsSubmitting(true);
      if (ruleToEdit) {
        const updated = await updateDropRule(ruleToEdit.id, {
          name: ruleName.trim(),
          message_pattern: effectivePattern,
          is_regex: isRegex,
          source_pattern: sourcePattern || null,
          app_pattern: appPattern || null,
          severity_threshold: severityThreshold,
          is_enabled: isEnabled,
          pattern_template: keepsTemplate ? patternTemplate : null,
        });
        onSuccess?.(updated);
      } else {
        const created = await createDropRule({
          name: ruleName.trim(),
          message_pattern: effectivePattern,
          is_regex: isRegex,
          source_pattern: sourcePattern || undefined,
          app_pattern: appPattern || undefined,
          severity_threshold: severityThreshold ?? undefined,
          is_enabled: isEnabled,
          pattern_template: keepsTemplate ? patternTemplate : undefined,
        });
        onSuccess?.(created);
      }
      onClose();
    } catch (err: any) {
      setTestResult({
        error: err.message || (ruleToEdit ? 'Failed to update drop rule.' : 'Failed to create drop rule.'),
      });
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleCloseAttempt}
      title={ruleToEdit ? 'Edit Ingestion Drop Rule' : 'Create Ingestion Drop Rule'}
      maxWidth="max-w-2xl"
    >
      <form onSubmit={handleSubmit} className="space-y-4 text-xs font-sans">
        <div>
          <div className="flex items-center justify-between mb-1">
            <label className={LABEL_TEXT_CLASS}>
              Rule Name <span className="text-danger-400">*</span>
            </label>
            <Tooltip content="Open Drop Rules Documentation">
              <a
                href="https://github.com/logshed/logshed/blob/main/docs/RULES_GUIDE.md#ingestion-drop-rules"
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-[10px] text-accent-400 hover:underline"
              >
                <span>Rule Guide &amp; Examples</span>
                <ExternalLink className="w-2.5 h-2.5" />
              </a>
            </Tooltip>
          </div>
          <TextField
            type="text"
            value={ruleName}
            onChange={(e) => setRuleName(e.target.value)}
            placeholder="e.g. CRON Chatter or Docker Healthchecks"
            maxLength={NAME_MAX_LENGTH}
            required
            autoFocus
          />
        </div>

        {newerPattern && (
          <p className="text-[11px] text-fg-muted" data-testid="newer-pattern-note">
            This is the newer form of the pattern. <NewerPatternNote newer={newerPattern} />{' '}
            {newerPattern.wider && <>It also covers lines the old pattern did not. </>}
            It matches these lines at any level: set a Severity Range to drop only some.
          </p>
        )}

        {showLogPattern && patternTemplate ? (
          <div className="space-y-1" data-testid="log-pattern">
            <div className="flex flex-wrap items-center gap-2">
              <span id="log-pattern-label" className={LABEL_TEXT_CLASS}>
                Log Pattern
              </span>
              <Badge tone="accent">FROM PATTERNS</Badge>
            </div>
            <div role="group" aria-labelledby="log-pattern-label" className="rounded bg-canvas border border-line px-2.5 py-2">
              <TemplateText template={patternTemplate} />
            </div>
            <p className="text-[11px] text-fg-muted">Matches lines with this shape. Each &lt;*&gt; matches one value; &lt;**&gt; matches several words.</p>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="link"
                size="sm"
                aria-expanded={showRegex}
                aria-controls="log-pattern-regex"
                onClick={() => setShowRegex((v) => !v)}
              >
                {showRegex ? 'Hide regex' : 'View regex'}
              </Button>
              <Button
                size="sm"
                ref={editExpressionRef}
                onClick={() => {
                  focusAfterSwapRef.current = 'expression';
                  setEditingExpression(true);
                }}
              >
                Edit expression
              </Button>
            </div>
            {showRegex && (
              <pre
                id="log-pattern-regex"
                className="font-mono text-[11px] text-fg-soft whitespace-pre-wrap break-all rounded bg-canvas border border-line-subtle px-2.5 py-1.5"
              >
                {messagePattern}
              </pre>
            )}
          </div>
        ) : (
          <>
            <div>
              <div className="flex items-center gap-2.5 mb-1">
                <label className={LABEL_TEXT_CLASS}>
                  Message Pattern <span className="text-fg-muted font-normal text-[11px]">(Optional if Host or App is selected)</span>
                </label>
                <HelpTip topic="Message Pattern">
                  Case-insensitive match string. Use * or leave empty to drop all messages matching the selected host or app.
                </HelpTip>
              </div>
              <TextField
                type="text"
                mono
                ref={expressionBoxRef}
                value={messagePattern}
                onChange={(e) => setMessagePattern(e.target.value)}
                placeholder="e.g. DHCPACK, query\s+from\b, probe, or * to match all messages"
                maxLength={MESSAGE_PATTERN_MAX_LENGTH}
              />
            </div>

            <Checkbox
              id="modal-is-regex-checkbox"
              label="Interpret message pattern as Regular Expression"
              checked={isRegex}
              onChange={(e) => changeIsRegex(e.target.checked)}
            />
            {patternTemplate !== null && (
              <div className="flex flex-wrap items-center gap-2 text-[11px] text-fg-muted">
                <span>{keepsTemplate ? 'The rule keeps its log pattern.' : 'Saving a new expression drops the log pattern.'}</span>
                <Button variant="link" size="sm" onClick={revertToLogPattern}>
                  Revert to log pattern
                </Button>
              </div>
            )}
          </>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {/* Host / IP Filter */}
          <div>
            <div className="flex items-center gap-2.5 mb-1">
              <span id="modal-host-label" className={LABEL_TEXT_CLASS}>
                Hosts or IPs (Optional)
              </span>
              <HelpTip topic="Hosts or IPs">
                Any one must match the alias or IP. Type a pattern such as 192.168.1.* or router* to add it.
              </HelpTip>
            </div>
            <MultiSelectDropdown
              label="Host"
              placeholder="Any host or IP"
              options={availableSources}
              selected={sources}
              onChange={(next) => {
                setSources(next);
                if (!sampleSource.trim() && next.length > 0) {
                  setSampleSource(next[0]);
                }
              }}
              allowCustomInput={true}
              variant="form"
              labelledBy="modal-host-label"
              optionHint={hostHint}
            />
            {sourceListTooLong ? (
              <span role="alert" className="text-[11px] text-danger-400 mt-1 block">
                The host list is longer than {RULE_FILTER_MAX_LENGTH} characters. Remove some, or use a wildcard pattern.
              </span>
            ) : null}
            {sources
              .filter((src) => hostAliases.aliasByIp.has(src.trim().toLowerCase()))
              .map((ip) => (
                <span key={ip} data-testid="host-ip-alias-note" className="text-[11px] text-fg-muted mt-1 block">
                  {ip} is the IP of {hostAliases.aliasByIp.get(ip.trim().toLowerCase())}, so this rule drops its logs either way.
                </span>
              ))}
          </div>

          {/* Application or Container Filter */}
          <div>
            <div className="flex items-center gap-2.5 mb-1">
              <span id="modal-app-label" className={LABEL_TEXT_CLASS}>
                Apps or Containers (Optional)
              </span>
              <HelpTip topic="Apps or Containers">Any one must match. Type a pattern such as smartbulb* to add it.</HelpTip>
            </div>
            <MultiSelectDropdown
              label="App"
              placeholder="Any app or container"
              options={availableApps}
              selected={apps}
              onChange={(next) => {
                setApps(next);
                if (!sampleApp.trim() && next.length > 0) {
                  setSampleApp(next[0]);
                }
              }}
              allowCustomInput={true}
              variant="form"
              labelledBy="modal-app-label"
            />
            {appListTooLong ? (
              <span role="alert" className="text-[11px] text-danger-400 mt-1 block">
                The app list is longer than {RULE_FILTER_MAX_LENGTH} characters. Remove some, or use a wildcard pattern.
              </span>
            ) : null}
          </div>
        </div>

        <div>
          <div className="flex items-center gap-2.5 mb-1">
            <label id="modal-severity-select-label" htmlFor="modal-severity-select" className={LABEL_TEXT_CLASS}>
              Severity Range (Optional)
            </label>
            <HelpTip topic="Severity Range">
              Only logs at this level or less severe are dropped. More severe logs are always kept. Leave blank to match
              every level.
            </HelpTip>
          </div>
          <SelectDropdown
            variant="panel"
            fieldClassName={SELECT_FIELD_CLASS}
            id="modal-severity-select"
            labelledBy="modal-severity-select-label"
            label="Severity Range (Optional)"
            options={SEVERITY_RANGE_OPTIONS}
            value={severityThreshold === null ? '' : severityThreshold.toString()}
            onChange={(v) => setSeverityThreshold(v === '' ? null : Number(v))}
          />
        </div>

        <Checkbox
          id="modal-is-enabled-checkbox"
          label={ruleToEdit ? 'Rule active' : 'Rule enabled immediately upon creation'}
          checked={isEnabled}
          onChange={(e) => setIsEnabled(e.target.checked)}
        />

        {/* Interactive Pattern Tester Section */}
        <div className="bg-canvas border border-line-subtle rounded-lg p-3 space-y-2.5">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-fg text-xs">Test Pattern Match</span>
            <Button
              variant="secondary"
              size="sm"
              onClick={handleTestPattern}
              disabled={isTesting || !hasFilterCriteria || !sampleMessage.trim()}
              icon={<Play className="w-3 h-3 text-accent-400" />}
            >
              <span>{isTesting ? 'Testing...' : 'Dry-Run Test'}</span>
            </Button>
          </div>

          <div>
            <label className="block text-fg-muted text-[11px] mb-1">Sample Log Message</label>
            <TextArea
              rows={2}
              mono
              value={sampleMessage}
              onChange={(e) => setSampleMessage(e.target.value)}
              ref={selection.boxRef}
              onSelect={selection.onSelect}
              placeholder="Paste a representative log line here..."
            />
            <div className="flex flex-wrap items-center gap-2 mt-1">
              <Button
                size="sm"
                icon={<TextSelect className="w-3 h-3 text-accent-400" aria-hidden="true" />}
                disabled={!selection.canUse}
                onClick={() => {
                  const next = selection.use();
                  setMessagePattern(next.pattern);
                  setIsRegex(next.isRegex);
                }}
              >
                Use selection as pattern
              </Button>
              {selection.problem ? (
                <span className="text-[11px] text-danger-400">{selection.problem}</span>
              ) : (
                <span className="text-[11px] text-fg-muted">Select the part of the line that repeats.</span>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <div>
              <label className="block text-fg-muted text-[11px] mb-0.5">Sample Host / IP</label>
              <TextField
                type="text"
                mono
                value={sampleSource}
                onChange={(e) => setSampleSource(e.target.value)}
                placeholder="e.g. 192.168.1.50"
              />
            </div>
            <div>
              <label className="block text-fg-muted text-[11px] mb-0.5">Sample App / Container</label>
              <TextField
                type="text"
                mono
                value={sampleApp}
                onChange={(e) => setSampleApp(e.target.value)}
                placeholder="e.g. dnsmasq"
              />
            </div>
            <div>
              <label id="modal-sample-severity-select-label" htmlFor="modal-sample-severity-select" className="block text-fg-muted text-[11px] mb-0.5">Sample Severity</label>
              <SelectDropdown
                variant="panel"
                fieldClassName={SELECT_FIELD_CLASS}
                id="modal-sample-severity-select"
                labelledBy="modal-sample-severity-select-label"
                label="Sample Severity"
                options={SAMPLE_SEVERITY_OPTIONS}
                value={sampleSeverity}
                onChange={setSampleSeverity}
              />
            </div>
          </div>

          {/* A rule made from a pattern starts with its values already masked */}
          {!ruleToEdit && !initialIsRegex && messagePattern.trim() !== '' &&
            (messagePattern.trim() === sampleMessage.trim() || messagePattern.trim() === initialMessage.trim()) && (
            <div
              data-testid="whole-line-pattern-hint"
              className="p-2 rounded-sm border text-[11px] bg-warning-950/40 border-warning-800/60 text-warning-300"
            >
              Tip: remove numbers, times or IDs that change between lines from the Message Pattern, so later logs match too.
            </div>
          )}

          {testResult && (
            <div
              className={`p-2 rounded border text-xs flex items-center justify-between ${
                testResult.error
                  ? 'bg-danger-950/40 border-danger-800/60 text-danger-300'
                  : testResult.matched
                  ? 'bg-success-950/40 border-success-800/60 text-success-300'
                  : 'bg-warning-950/40 border-warning-800/60 text-warning-300'
              }`}
            >
              <div className="flex items-center gap-1.5">
                <span className="font-semibold">
                  {testResult.error
                    ? 'Error:'
                    : testResult.matched
                    ? 'Rule Matched'
                    : 'No Match'}
                </span>
                <span className="text-[11px]">
                  {testResult.error
                    ? testResult.error
                    : testResult.matched
                    ? 'Incoming logs matching this sample would be discarded.'
                    : 'The sample did not match the pattern or criteria.'}
                </span>
              </div>
            </div>
          )}
        </div>

        <RulePreviewPanel
          request={{
            message_pattern: messagePattern.trim() || '*',
            is_regex: isRegex,
            source_pattern: sourcePattern || undefined,
            app_pattern: appPattern || undefined,
            severity_threshold: severityThreshold,
          }}
          run={previewDropRule}
          verb="dropped"
          note="Only stored logs are counted: logs that drop rules already discarded (this one too, once saved) were never stored."
          compare={
            patternCount24h !== null
              ? `The pattern counted ${patternCount24h.toLocaleString()} ${patternCount24h === 1 ? 'log' : 'logs'} in the last 24 hours (by the logs' own time, in 15-minute blocks).`
              : undefined
          }
          disabled={!hasFilterCriteria || sourceListTooLong || appListTooLong}
        />

        <div className="flex items-center justify-between gap-2 pt-2 border-t border-line-subtle">
          {ruleToEdit ? (
            <Button
              variant="secondary"
              size="sm"
              onClick={handleResetInModal}
              disabled={isResetting || currentCount === 0}
              aria-label="Reset counter to 0"
              title="Reset dropped counter to 0"
              icon={<RotateCcw className={`w-3.5 h-3.5 ${isResetting ? 'animate-spin' : ''}`} />}
            >
              <span>Reset counter to 0 ({currentCount.toLocaleString()})</span>
            </Button>
          ) : (
            <div />
          )}
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              onClick={handleCloseAttempt}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              variant="primary"
              disabled={isSubmitting || !hasFilterCriteria || sourceListTooLong || appListTooLong}
            >
              {isSubmitting
                ? ruleToEdit
                  ? 'Saving...'
                  : 'Creating...'
                : ruleToEdit
                ? 'Save Changes'
                : 'Create Rule'}
            </Button>
          </div>
        </div>
      </form>

      <ConfirmDialog
        isOpen={showEveryLogConfirm}
        title="Drop every log that matches?"
        onCancel={() => setShowEveryLogConfirm(false)}
        onConfirm={() => {
          setShowEveryLogConfirm(false);
          void saveRule();
        }}
        confirmLabel="Drop every matching log"
        confirmVariant="danger"
        testId="drop-every-log-confirm"
      >
        <p>
          This rule has no message pattern, so every log {everyLogScope(sources, apps, severityThreshold)} is
          discarded as it arrives. Those logs are not stored, not shown in the Console and not counted by alert
          rules, and cannot be recovered. Add a message pattern to drop only some of them.
        </p>
      </ConfirmDialog>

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


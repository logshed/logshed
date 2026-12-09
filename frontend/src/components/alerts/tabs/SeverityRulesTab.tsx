import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowDownUp, Download, Edit2, Plus, RefreshCw, Trash2, Upload } from 'lucide-react';
import { SeverityRule } from '../../../types.ts';
import {
  deleteSeverityRule,
  exportAllSeverityRules,
  exportSingleSeverityRule,
  fetchSeverityRules,
  importSeverityRules,
  reorderSeverityRules,
  resetAllSeverityRuleCounters,
  updateSeverityRule,
} from '../../../api/severityRules.ts';
import { fetchLogFacets } from '../../../api/logs.ts';
import { slugify } from '../../../utils/formatters.ts';
import { ConfirmDialog } from '../../common/ConfirmDialog.tsx';
import { useSerialReorder } from '../../../utils/useSerialReorder.ts';
import { useReorderableList } from '../../../utils/useReorderableList.ts';
import { downloadRuleExport, importRuleFile } from '../../../utils/ruleTransfer.ts';
import { splitPatternList } from '../../../utils/patternList.ts';
import { useFlash } from '../../../utils/hooks.ts';
import { buttonClass } from '../../common/Button.tsx';
import { Card } from '../../common/Card.tsx';
import { Tooltip } from '../../common/Tooltip.tsx';
import { HelpTip } from '../../common/HelpTip.tsx';
import { RuleOrderControls } from '../RuleOrderControls.tsx';
import { ResetCountersButton } from '../ResetCountersButton.tsx';
import { SeverityRuleModal } from '../SeverityRuleModal.tsx';
import { severityName } from '../../../utils/severityLabels.ts';

export interface SeverityRulesTabProps {
  onRulesChange?: (rules: SeverityRule[]) => void;
}

/** "Sent as Error (3), stored as Info (6)" or "Stored as Info (6)" for a rule's row. */
export function severityChange(rule: Pick<SeverityRule, 'sent_severity' | 'new_severity'>): string {
  const stored = `stored as ${severityName(rule.new_severity)}`;
  return rule.sent_severity != null ? `Sent as ${severityName(rule.sent_severity)}, ${stored}` : `Any severity, ${stored}`;
}

export const SeverityRulesTab: React.FC<SeverityRulesTabProps> = ({ onRulesChange }) => {
  const [rules, setRules] = useState<SeverityRule[]>([]);
  const [hasLoaded, setHasLoaded] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [isModalOpen, setIsModalOpen] = useState<boolean>(false);
  const [ruleToEdit, setRuleToEdit] = useState<SeverityRule | null>(null);
  const [ruleToDelete, setRuleToDelete] = useState<SeverityRule | null>(null);
  // Success messages clear after 3 seconds; errors stay until replaced
  const [feedbackMsg, flashFeedback, setFeedbackMsg] = useFlash<{ text: string; isError: boolean }>(3000);
  const [availableSources, setAvailableSources] = useState<string[]>([]);
  const [availableApps, setAvailableApps] = useState<string[]>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadRules = useCallback(async () => {
    try {
      setIsLoading(true);
      setRules(await fetchSeverityRules());
      setHasLoaded(true);
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to load severity rules.', isError: true });
    } finally {
      setIsLoading(false);
    }
  }, [setFeedbackMsg]);

  useEffect(() => {
    loadRules();
    fetchLogFacets()
      .then((res) => {
        setAvailableSources(res.sources || []);
        setAvailableApps(res.apps || []);
      })
      .catch(() => {});
  }, [loadRules]);

  useEffect(() => {
    if (hasLoaded) onRulesChange?.(rules);
  }, [rules, hasLoaded, onRulesChange]);

  const handleReorder = useSerialReorder<SeverityRule>(rules, setRules, reorderSeverityRules, (message) =>
    setFeedbackMsg({ text: message, isError: true })
  );
  const { draggedIndex, moveItem, dragProps } = useReorderableList(rules, handleReorder);

  const handleToggleStatus = async (rule: SeverityRule) => {
    try {
      const updated = await updateSeverityRule(rule.id, { is_enabled: !rule.is_enabled });
      setRules((prev) => prev.map((r) => (r.id === rule.id ? updated : r)));
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to update rule status.', isError: true });
    }
  };

  const handleDeleteRule = async (ruleId: number) => {
    try {
      await deleteSeverityRule(ruleId);
      setRules((prev) => prev.filter((r) => r.id !== ruleId));
      flashFeedback({ text: 'Severity rule deleted.', isError: false });
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to delete the severity rule.', isError: true });
    }
  };

  const openCreate = () => {
    setRuleToEdit(null);
    setIsModalOpen(true);
  };

  const totalChanged = rules.reduce((acc, r) => acc + (r.changed_count || 0), 0);
  const countedRules = rules.filter((r) => (r.changed_count || 0) > 0).length;

  const handleResetAll = async () => {
    try {
      await resetAllSeverityRuleCounters();
      flashFeedback({ text: 'Every severity rule counter is back to 0.', isError: false });
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to reset the counters.', isError: true });
    }
    await loadRules();
  };

  return (
    <Card padding="flush">
      <div className="px-5 py-4 border-b border-line flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <h3 className="text-xs font-semibold text-fg-soft uppercase tracking-wider flex items-center gap-2">
            <ArrowDownUp className="w-4 h-4 text-accent-500" />
            <span>Severity Rules</span>
          </h3>
          <HelpTip topic="Severity Rules">
            Store lines that a sender marks too high or too low with the severity they mean. They run before the drop
            rules, and the first matching rule decides. The log drawer still shows the severity a line was sent with.
          </HelpTip>
        </div>

        <div className="flex flex-wrap items-center gap-2 self-start sm:self-auto sm:shrink-0">
          {totalChanged > 0 && (
            <span className="text-[11px] px-1.5 py-0.5 rounded-sm bg-success-950/60 border border-success-800 text-success-300 font-mono whitespace-nowrap">
              {totalChanged.toLocaleString()} changed
            </span>
          )}
          <Tooltip content="Refresh rules">
            <button
              type="button"
              onClick={loadRules}
              disabled={isLoading}
              className="p-2 rounded-lg text-fg-muted hover:text-fg-max bg-raised hover:bg-raised-hover border border-line transition cursor-pointer disabled:opacity-50"
              aria-label="Refresh"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
            </button>
          </Tooltip>
          <ResetCountersButton
            ruleNoun="severity rule"
            ruleCount={countedRules}
            total={totalChanged}
            unit={['changed line', 'changed lines']}
            keeps="Lines changed from now on count from 1. Stored lines keep their severity."
            onReset={handleResetAll}
          />
          <Tooltip content="Export all severity rules">
            <button
              type="button"
              onClick={() =>
                downloadRuleExport(exportAllSeverityRules, 'logshed-severity-rules.json', setFeedbackMsg, 'Failed to export severity rules.')
              }
              className={buttonClass('secondary', 'md')}
            >
              <Download className="w-3.5 h-3.5" />
              <span>Export All</span>
            </button>
          </Tooltip>
          <input
            type="file"
            ref={fileInputRef}
            onChange={(e) => importRuleFile(e, importSeverityRules, setFeedbackMsg, loadRules)}
            accept=".json,application/json"
            className="hidden"
          />
          <Tooltip content="Import severity rules from JSON file">
            <button type="button" onClick={() => fileInputRef.current?.click()} className={buttonClass('secondary', 'md')}>
              <Upload className="w-3.5 h-3.5" />
              <span>Import</span>
            </button>
          </Tooltip>
          <Tooltip content="Create a new severity rule">
            <button type="button" onClick={openCreate} className={buttonClass('primary', 'md')}>
              <Plus className="w-3.5 h-3.5" />
              <span>New Rule</span>
            </button>
          </Tooltip>
        </div>
      </div>

      {feedbackMsg && (
        <div
          className={`m-4 p-2.5 rounded-lg border text-xs flex items-center justify-between ${
            feedbackMsg.isError
              ? 'bg-danger-950/60 border-danger-800 text-danger-300'
              : 'bg-success-950/60 border-success-800 text-success-300'
          }`}
        >
          <span>{feedbackMsg.text}</span>
          <button onClick={() => setFeedbackMsg(null)} className="text-fg-muted hover:text-fg cursor-pointer" aria-label="Dismiss">
            &times;
          </button>
        </div>
      )}

      {rules.length === 0 ? (
        <div className="p-10 text-center space-y-3">
          <div className="p-3 bg-raised text-fg-muted rounded-full w-12 h-12 mx-auto flex items-center justify-center">
            <ArrowDownUp className="w-6 h-6" />
          </div>
          <p className="text-xs text-fg-soft font-medium">No severity rules configured yet.</p>
          <p className="text-xs text-fg-muted max-w-md mx-auto">
            When an app sends harmless lines as errors or alerts, a severity rule stores them with the severity they mean.
          </p>
          <div className="flex justify-center pt-2">
            <button type="button" onClick={openCreate} className={buttonClass('primary', 'md')}>
              <Plus className="w-3.5 h-3.5" />
              <span>Create Severity Rule</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="divide-y divide-line-subtle">
          {rules.map((rule, index) => (
            <div
              key={rule.id}
              data-testid={`severity-rule-row-${rule.id}`}
              {...dragProps(index)}
              className={`p-4 transition flex flex-col md:flex-row md:items-center justify-between gap-4 ${
                draggedIndex === index ? 'opacity-40 bg-raised/60' : ''
              } ${rule.is_enabled ? 'hover:bg-surface-hover/40' : 'opacity-60 bg-canvas/20'}`}
            >
              <div className="flex items-start gap-3 min-w-0 flex-1">
                <RuleOrderControls ruleId={rule.id} index={index} count={rules.length} onMove={moveItem} />
                <div className="space-y-1.5 min-w-0 flex-1">
                  <div className="text-xs font-medium text-fg wrap-anywhere">{rule.name}</div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="px-1.5 py-0.5 rounded-sm text-[10px] font-mono bg-raised text-fg-soft border border-line-hover">
                      {severityChange(rule)}
                    </span>
                    {(rule.changed_count || 0) > 0 && (
                      <span className="px-1.5 py-0.5 rounded-sm text-[10px] font-mono bg-success-950/40 text-success-300 border border-success-800/40">
                        {rule.changed_count.toLocaleString()} changed
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-fg-muted">
                    <span className="wrap-break-word min-w-0">
                      {splitPatternList(rule.source_pattern).length > 1 ? 'Hosts' : 'Host'}:{' '}
                      {rule.source_pattern ? (
                        <span className="font-mono text-fg-soft">{rule.source_pattern}</span>
                      ) : (
                        <span className="italic">Any</span>
                      )}
                    </span>
                    <span className="wrap-break-word min-w-0">
                      {splitPatternList(rule.app_pattern).length > 1 ? 'Apps' : 'App'}:{' '}
                      {rule.app_pattern ? (
                        <span className="font-mono text-fg-soft">{rule.app_pattern}</span>
                      ) : (
                        <span className="italic">Any</span>
                      )}
                    </span>
                    <span className="flex items-baseline gap-1 min-w-0 max-w-full">
                      <span className="shrink-0">{rule.is_regex ? 'Regex:' : 'Pattern:'}</span>
                      {rule.message_pattern && rule.message_pattern !== '*' ? (
                        <span title={rule.message_pattern} className="font-mono text-fg-soft truncate max-w-[16rem] sm:max-w-xs">
                          {rule.message_pattern}
                        </span>
                      ) : (
                        <span className="italic">Any</span>
                      )}
                    </span>
                  </div>
                </div>
              </div>

              <div className="flex items-center gap-2.5 shrink-0">
                <Tooltip content={rule.is_enabled ? 'Click to disable' : 'Click to enable'}>
                  <button
                    type="button"
                    onClick={() => handleToggleStatus(rule)}
                    className={`px-2 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider transition cursor-pointer ${
                      rule.is_enabled
                        ? 'bg-success-950 text-success-400 border border-success-800'
                        : 'bg-raised text-fg-muted border border-line'
                    }`}
                  >
                    {rule.is_enabled ? 'Active' : 'Disabled'}
                  </button>
                </Tooltip>
                <Tooltip content="Export rule">
                  <button
                    type="button"
                    onClick={() =>
                      downloadRuleExport(
                        () => exportSingleSeverityRule(rule.id),
                        `${slugify(rule.name) || `severity-rule-${rule.id}`}.json`,
                        setFeedbackMsg,
                        'Failed to export the severity rule.'
                      )
                    }
                    aria-label={`Export rule ${rule.id}`}
                    className="p-1.5 text-fg-muted hover:text-fg hover:bg-raised rounded-sm transition cursor-pointer"
                  >
                    <Download className="w-3.5 h-3.5" />
                  </button>
                </Tooltip>
                <Tooltip content="Edit rule">
                  <button
                    type="button"
                    onClick={() => {
                      setRuleToEdit(rule);
                      setIsModalOpen(true);
                    }}
                    aria-label={`Edit rule ${rule.id}`}
                    className="p-1.5 text-fg-muted hover:text-fg hover:bg-raised rounded-sm transition cursor-pointer"
                  >
                    <Edit2 className="w-3.5 h-3.5" />
                  </button>
                </Tooltip>
                <Tooltip content="Delete rule">
                  <button
                    type="button"
                    onClick={() => setRuleToDelete(rule)}
                    aria-label={`Delete rule ${rule.id}`}
                    className="p-1.5 text-fg-muted hover:text-danger-400 hover:bg-danger-950/20 rounded-sm transition cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </Tooltip>
              </div>
            </div>
          ))}
        </div>
      )}

      {ruleToDelete && (
        <ConfirmDialog
          isOpen={!!ruleToDelete}
          title="Delete Severity Rule"
          look="notice"
          onCancel={() => setRuleToDelete(null)}
          onConfirm={async () => {
            const id = ruleToDelete.id;
            setRuleToDelete(null);
            await handleDeleteRule(id);
          }}
          confirmIcon={<Trash2 className="w-3.5 h-3.5" />}
          confirmLabel="Delete Rule"
        >
          <p className="font-semibold text-fg-strong text-xs">Delete the severity rule “{ruleToDelete.name}”?</p>
          <p className="text-fg-muted leading-relaxed">
            New matching lines keep the severity they are sent with. Lines stored already keep the severity the rule gave them.
          </p>
        </ConfirmDialog>
      )}

      <SeverityRuleModal
        isOpen={isModalOpen}
        onClose={() => {
          setIsModalOpen(false);
          setRuleToEdit(null);
        }}
        ruleToEdit={ruleToEdit}
        availableSources={availableSources}
        availableApps={availableApps}
        onSuccess={(saved) => {
          setRules((prev) =>
            prev.some((r) => r.id === saved.id) ? prev.map((r) => (r.id === saved.id ? saved : r)) : [...prev, saved]
          );
          flashFeedback({ text: ruleToEdit ? 'Severity rule updated.' : 'Severity rule created.', isError: false });
        }}
      />
    </Card>
  );
};

export default SeverityRulesTab;

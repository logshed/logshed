import React, { useEffect, useState, useCallback, useRef } from 'react';
import {
  FilterX,
  Plus,
  Trash2,
  Edit2,
  Zap,
  Download,
} from 'lucide-react';
import { DropPreset, DropRule } from '../../../types.ts';
import {
  fetchDropRules,
  updateDropRule,
  deleteDropRule,
  fetchDropPresets,
  installDropPreset,
  exportAllDropRules,
  exportSingleDropRule,
  importDropRules,
  reorderDropRules,
  resetAllDropRuleCounters,
} from '../../../api/dropRules.ts';
import { fetchLogFacets } from '../../../api/logs.ts';
import { slugify } from '../../../utils/formatters.ts';
import { ConfirmDialog } from '../../common/ConfirmDialog.tsx';
import { useSerialReorder } from '../../../utils/useSerialReorder.ts';
import { useReorderableList } from '../../../utils/useReorderableList.ts';
import { downloadRuleExport, importRuleFile } from '../../../utils/ruleTransfer.ts';
import { lessSevereLabel } from '../../../utils/severityLabels.ts';
import { CreateDropRuleModal } from '../CreateDropRuleModal.tsx';
import { splitPatternList } from '../../../utils/patternList.ts';
import { DropPresetsModal } from '../DropPresetsModal.tsx';
import { NewerPatternNote } from '../NewerPatternNote.tsx';
import { RuleOrderControls } from '../RuleOrderControls.tsx';
import { RuleCardHeader } from '../RuleCardHeader.tsx';
import { useFlash } from '../../../utils/hooks.ts';
import { Button, IconButton } from '../../common/Button.tsx';
import { StatusToggle } from '../../common/StatusToggle.tsx';
import { Card } from '../../common/Card.tsx';
import { Badge } from '../../common/Badge.tsx';
import { Tooltip } from '../../common/Tooltip.tsx';
import { TemplateText } from '../../logs/TemplateText.tsx';

export interface DropRulesTabProps {
  onRulesChange?: (rules: DropRule[]) => void;
}


export const DropRulesTab: React.FC<DropRulesTabProps> = ({ onRulesChange }) => {
  const [rules, setRules] = useState<DropRule[]>([]);
  const [presets, setPresets] = useState<DropPreset[]>([]);
  const [isPresetsModalOpen, setIsPresetsModalOpen] = useState<boolean>(false);
  const [installingPresetId, setInstallingPresetId] = useState<string | null>(null);
  const [hasLoaded, setHasLoaded] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(false);
  const [isModalOpen, setIsModalOpen] = useState<boolean>(false);
  const [ruleToEdit, setRuleToEdit] = useState<DropRule | null>(null);
  // The edit dialog opened by Update rule, filled in from the rule's newer pattern
  const [updatesToNewer, setUpdatesToNewer] = useState<boolean>(false);
  const [ruleToDelete, setRuleToDelete] = useState<DropRule | null>(null);
  // Success messages clear after 3 seconds; errors stay until replaced
  const [feedbackMsg, flashFeedback, setFeedbackMsg] = useFlash<{ text: string; isError: boolean }>(3000);
  const [availableSources, setAvailableSources] = useState<string[]>([]);
  const [availableApps, setAvailableApps] = useState<string[]>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadRules = useCallback(async () => {
    try {
      setIsLoading(true);
      const data = await fetchDropRules();
      setRules(data);
      setHasLoaded(true);
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to load drop rules.', isError: true });
    } finally {
      setIsLoading(false);
    }
  }, [setFeedbackMsg]);

  const loadPresets = useCallback(async () => {
    try {
      const data = await fetchDropPresets();
      setPresets(data);
    } catch {
      // Ignore preset load error
    }
  }, []);

  useEffect(() => {
    loadRules();
    loadPresets();
    fetchLogFacets()
      .then((res) => {
        setAvailableSources(res.sources || []);
        setAvailableApps(res.apps || []);
      })
      .catch(() => {});
  }, [loadRules, loadPresets]);

  useEffect(() => {
    if (!hasLoaded) return;
    onRulesChange?.(rules);
  }, [rules, hasLoaded, onRulesChange]);

  const handleReorder = useSerialReorder<DropRule>(
    rules,
    setRules,
    reorderDropRules,
    (message) => setFeedbackMsg({ text: message, isError: true })
  );
  const { draggedIndex, moveItem, dragProps } = useReorderableList(rules, handleReorder);

  // A saved, switched or deleted rule may be the one that covers another rule's newer pattern
  const refreshNewerPatterns = () => {
    if (rules.some((r) => r.newer_pattern)) void loadRules();
  };

  const openEdit = (rule: DropRule, toNewer: boolean) => {
    setRuleToEdit(rule);
    setUpdatesToNewer(toNewer);
    setIsModalOpen(true);
  };

  const handleInstallPreset = async (preset: DropPreset) => {
    setInstallingPresetId(preset.id);
    try {
      const installed = await installDropPreset(preset.id);
      setRules((prev) => [...prev, installed]);
      flashFeedback({ text: `Drop preset "${preset.name}" installed.`, isError: false });
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to install drop preset.', isError: true });
    } finally {
      setInstallingPresetId(null);
    }
  };

  const handleToggleStatus = async (rule: DropRule) => {
    try {
      const updated = await updateDropRule(rule.id, { is_enabled: !rule.is_enabled });
      setRules((prev) => prev.map((r) => (r.id === rule.id ? updated : r)));
      refreshNewerPatterns();
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to update rule status.', isError: true });
    }
  };

  const handleDeleteRule = async (ruleId: number) => {
    try {
      await deleteDropRule(ruleId);
      setRules((prev) => prev.filter((r) => r.id !== ruleId));
      refreshNewerPatterns();
      flashFeedback({ text: 'Drop rule deleted.', isError: false });
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to delete drop rule.', isError: true });
    }
  };

  const handleExportAll = () =>
    downloadRuleExport(exportAllDropRules, 'logshed-drop-rules.json', setFeedbackMsg, 'Failed to export drop rules.');

  const handleExportSingle = (rule: DropRule) =>
    downloadRuleExport(
      () => exportSingleDropRule(rule.id),
      rule.name ? `${slugify(rule.name)}.json` : `drop-rule-${rule.id}.json`,
      setFeedbackMsg,
      'Failed to export drop rule.'
    );

  const handleFileImport = (e: React.ChangeEvent<HTMLInputElement>) =>
    importRuleFile(e, importDropRules, setFeedbackMsg, loadRules);

  const totalDropped = rules.reduce((acc, r) => acc + (r.dropped_count || 0), 0);
  const countedRules = rules.filter((r) => (r.dropped_count || 0) > 0).length;

  const handleResetAll = async () => {
    try {
      await resetAllDropRuleCounters();
      flashFeedback({ text: 'Every drop rule counter is back to 0.', isError: false });
    } catch (err: any) {
      setFeedbackMsg({ text: err.message || 'Failed to reset the counters.', isError: true });
    }
    await loadRules();
  };

  return (
    <Card padding="flush">
      <RuleCardHeader
        title="Drop Rules"
        icon={<FilterX />}
        help="Drop repetitive syslog or container chatter before it is stored. These rules run after the severity rules. Dropped logs are counted, not kept, and trigger no alerts."
        counter={{ total: totalDropped, label: 'dropped' }}
        refresh={{ onRefresh: loadRules, isLoading }}
        presets={{
          onOpen: () => setIsPresetsModalOpen(true),
          title: 'Browse and install pre-configured drop rule presets',
          menuSubtitle: 'Install pre-built drop rules',
        }}
        onExportAll={handleExportAll}
        onFileImport={handleFileImport}
        fileInputRef={fileInputRef}
        resetCounters={{
          ruleNoun: 'drop rule',
          ruleCount: countedRules,
          total: totalDropped,
          unit: ['dropped log', 'dropped logs'],
          subtitleUnit: ['dropped', 'dropped'],
          keeps: 'Logs dropped from now on count from 1.',
          onReset: handleResetAll,
        }}
        onCreateNew={() => {
          setRuleToEdit(null);
          setIsModalOpen(true);
        }}
        createTitle="Create a new ingestion drop rule"
      />

      {feedbackMsg && (
        <div
          className={`m-4 p-2.5 rounded-lg border text-xs flex items-center justify-between ${
            feedbackMsg.isError
              ? 'bg-danger-950/60 border-danger-800 text-danger-300'
              : 'bg-success-950/60 border-success-800 text-success-300'
          }`}
        >
          <span>{feedbackMsg.text}</span>
          <IconButton size="sm" label="Dismiss" onClick={() => setFeedbackMsg(null)}>
            &times;
          </IconButton>
        </div>
      )}

      {rules.length === 0 ? (
        <div className="p-10 text-center space-y-3">
          <div className="p-3 bg-raised text-fg-muted rounded-full w-12 h-12 mx-auto flex items-center justify-center">
            <FilterX className="w-6 h-6" />
          </div>
          <p className="text-xs text-fg-soft font-medium">No drop rules configured yet.</p>
          <p className="text-xs text-fg-muted max-w-md mx-auto">
            Drop noisy logs before they are stored.
          </p>
          <div className="flex flex-wrap justify-center gap-2 pt-2">
            <Button
              variant="secondary"
              onClick={() => setIsPresetsModalOpen(true)}
              icon={<Zap className="w-3.5 h-3.5 text-accent-500" />}
            >
              <span>Browse Presets</span>
            </Button>
            <Button
              variant="primary"
              onClick={() => {
                setRuleToEdit(null);
                setIsModalOpen(true);
              }}
              icon={<Plus className="w-3.5 h-3.5" />}
            >
              <span>Create Drop Rule</span>
            </Button>
          </div>
        </div>
      ) : (
        <div className="divide-y divide-line-subtle">
          {rules.map((rule, index) => {
            const ruleDisplayName = rule.name || rule.app_pattern || rule.source_pattern || 'Drop Rule';
            const coveredBy = rules.find((r) => r.id === rule.newer_pattern_rule_id);
            return (
              <div
                key={rule.id}
                data-testid={`drop-rule-row-${rule.id}`}
                {...dragProps(index)}
                className={`p-4 transition flex flex-col md:flex-row md:items-center justify-between gap-4 ${
                  draggedIndex === index ? 'opacity-40 bg-raised/60' : ''
                } ${
                  rule.is_enabled ? 'hover:bg-surface-hover/40' : 'opacity-60 bg-canvas/20'
                }`}
              >
                <div className="flex items-start gap-3 min-w-0 flex-1">
                  <RuleOrderControls ruleId={rule.id} index={index} count={rules.length} onMove={moveItem} />

                  <div className="space-y-1.5 min-w-0 flex-1">
                    {/* The name has a line of its own and wraps anywhere, so the badges always start the next row */}
                    <div className="text-xs font-medium text-fg wrap-anywhere">{ruleDisplayName}</div>
                    <div className="flex flex-wrap items-center gap-2">
                      {rule.pattern_template ? (
                        <Badge tone="accent" code>
                          LOG PATTERN
                        </Badge>
                      ) : (
                        <span className="px-1.5 py-0.5 rounded-sm text-[10px] font-mono uppercase bg-raised text-fg-soft border border-line-hover">
                          {rule.is_regex ? 'Regex' : 'Substring'}
                        </span>
                      )}
                      {(rule.dropped_count || 0) > 0 && (
                        <span className="px-1.5 py-0.5 rounded-sm text-[10px] font-mono bg-success-950/40 text-success-300 border border-success-800/40">
                          {(rule.dropped_count || 0).toLocaleString()} dropped
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-fg-muted">
                      <span className="wrap-break-word min-w-0">
                        {splitPatternList(rule.source_pattern).length > 1 ? 'Hosts' : 'Host'}:{' '}
                        {rule.source_pattern ? (
                          <span className="font-mono text-fg-soft">{rule.source_pattern}</span>
                        ) : (
                          <span className="text-fg-muted italic">Any</span>
                        )}
                      </span>
                      <span className="wrap-break-word min-w-0">
                        {splitPatternList(rule.app_pattern).length > 1 ? 'Apps' : 'App'}:{' '}
                        {rule.app_pattern ? (
                          <span className="font-mono text-fg-soft">{rule.app_pattern}</span>
                        ) : (
                          <span className="text-fg-muted italic">Any</span>
                        )}
                      </span>
                      <span className="flex items-baseline gap-1 min-w-0 max-w-full">
                        <span className="shrink-0">Pattern:</span>
                        {rule.pattern_template ? (
                          <Tooltip content={rule.pattern_template} wide>
                            <span className="truncate max-w-[16rem] sm:max-w-xs" data-testid={`drop-rule-template-${rule.id}`}>
                              <TemplateText template={rule.pattern_template} chipTooltips={false} />
                            </span>
                          </Tooltip>
                        ) : rule.message_pattern && rule.message_pattern !== '*' ? (
                          <span title={rule.message_pattern}
                            className="font-mono text-fg-soft truncate max-w-[16rem] sm:max-w-xs"
                          >
                            {rule.message_pattern}
                          </span>
                        ) : (
                          <span className="text-fg-muted italic">Any</span>
                        )}
                      </span>
                      <span>
                        Severity:{' '}
                        <span className="text-fg-soft">
                          {rule.severity_threshold != null
                            ? lessSevereLabel(rule.severity_threshold)
                            : 'Any'}
                        </span>
                      </span>
                    </div>

                    {rule.newer_pattern && (
                      <div
                        data-testid={`newer-pattern-${rule.id}`}
                        className="flex flex-wrap items-center justify-between gap-2 p-2 rounded-sm border text-[11px] bg-warning-950/40 border-warning-800/60 text-warning-300"
                      >
                        <span className="min-w-0">
                          <strong className="font-semibold">No longer matches new logs.</strong>{' '}
                          <NewerPatternNote newer={rule.newer_pattern} />
                          {coveredBy && <> The rule &quot;{coveredBy.name || 'Drop Rule'}&quot; already drops them.</>}
                        </span>
                        {coveredBy ? (
                          <Button size="sm" onClick={() => setRuleToDelete(rule)} aria-label={`Delete ${ruleDisplayName}`}>
                            Delete
                          </Button>
                        ) : (
                          <Button size="sm" onClick={() => openEdit(rule, true)} aria-label={`Update rule ${ruleDisplayName}`}>
                            Update rule
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                </div>

                {/* Actions */}
                <div className="flex items-center gap-2.5 shrink-0">
                  <StatusToggle
                    enabled={rule.is_enabled}
                    onClick={() => handleToggleStatus(rule)}
                  />

                  <IconButton
                    label={`Export rule ${rule.id}`}
                    title="Export rule"
                    onClick={() => handleExportSingle(rule)}
                  >
                    <Download className="w-3.5 h-3.5" />
                  </IconButton>

                  <IconButton
                    label={`Edit rule ${rule.id}`}
                    title="Edit rule"
                    onClick={() => openEdit(rule, false)}
                  >
                    <Edit2 className="w-3.5 h-3.5" />
                  </IconButton>

                  <IconButton
                    variant="danger"
                    label={`Delete rule ${rule.id}`}
                    title="Delete rule"
                    onClick={() => setRuleToDelete(rule)}
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </IconButton>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Delete Rule Confirmation Modal */}
      {ruleToDelete && (
        <ConfirmDialog
          isOpen={!!ruleToDelete}
          title="Delete Ingestion Drop Rule"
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
          <p className="font-semibold text-fg-strong text-xs">
            Delete this drop rule?
          </p>
          <p className="text-fg-muted leading-relaxed">
            {ruleToDelete.newer_pattern
              ? 'It matches no new logs, so deleting it does not change which logs are stored.'
              : 'Incoming matching logs will no longer be discarded and will resume being stored in SQLite and indexed by FTS5.'}
          </p>
          <div className="p-2.5 rounded-sm bg-canvas/80 border border-line font-mono text-[11px] text-fg-soft space-y-1">
            <div>
              <span className="text-fg-muted">Name:</span> {ruleToDelete.name || ruleToDelete.app_pattern || ruleToDelete.source_pattern || 'Drop Rule'}
            </div>
            {ruleToDelete.source_pattern && (
              <div><span className="text-fg-muted">Host:</span> {ruleToDelete.source_pattern}</div>
            )}
            {ruleToDelete.app_pattern && (
              <div><span className="text-fg-muted">App:</span> {ruleToDelete.app_pattern}</div>
            )}
            {ruleToDelete.pattern_template ? (
              <div><span className="text-fg-muted">Log pattern:</span> <TemplateText template={ruleToDelete.pattern_template} chipTooltips={false} /></div>
            ) : ruleToDelete.message_pattern && (
              <div><span className="text-fg-muted">Pattern:</span> {ruleToDelete.message_pattern}</div>
            )}
            {ruleToDelete.severity_threshold != null && (
              <div><span className="text-fg-muted">Severity:</span> {lessSevereLabel(ruleToDelete.severity_threshold)}</div>
            )}
            {ruleToDelete.dropped_count > 0 && (
              <div className="text-fg-muted text-[11px] pt-1 border-t border-line-subtle">
                Total logs dropped by this rule: {ruleToDelete.dropped_count.toLocaleString()}
              </div>
            )}
          </div>
        </ConfirmDialog>
      )}

      {/* Create / Edit Rule Modal with Interactive Pattern Tester */}
      <CreateDropRuleModal
        isOpen={isModalOpen}
        onClose={() => {
          setIsModalOpen(false);
          setRuleToEdit(null);
        }}
        ruleToEdit={ruleToEdit}
        newerPattern={updatesToNewer ? ruleToEdit?.newer_pattern : null}
        availableSources={availableSources}
        availableApps={availableApps}
        onSuccess={(savedRule) => {
          setRules((prev) => {
            const exists = prev.some((r) => r.id === savedRule.id);
            if (exists) {
              return prev.map((r) => (r.id === savedRule.id ? savedRule : r));
            }
            return [...prev, savedRule];
          });
          refreshNewerPatterns();
          flashFeedback({
            text: ruleToEdit ? 'Drop rule updated successfully.' : 'Drop rule created successfully.',
            isError: false,
          });
        }}
      />

      {/* Drop Presets Modal */}
      <DropPresetsModal
        isOpen={isPresetsModalOpen}
        onClose={() => setIsPresetsModalOpen(false)}
        presets={presets}
        rules={rules}
        onInstallPreset={handleInstallPreset}
        installingPresetId={installingPresetId}
      />
    </Card>
  );
};

export default DropRulesTab;

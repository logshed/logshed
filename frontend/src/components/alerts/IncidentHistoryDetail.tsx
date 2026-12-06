import React, { useState, useMemo, useEffect, useRef } from 'react';
import {
  Sparkles,
  Brain,
  Bell,
  Zap,
  AlertCircle,
  ChevronDown,
  ChevronRight,
  Info,
  Calendar,
  Wrench,
  MessageSquare,
  Radio,
  Hourglass,
  CheckCircle2,
  RefreshCw,
} from 'lucide-react';
import { AlertHistoryItem } from '../../types.ts';
import { fetchAlertHistoryItem, retryAlertHistoryAi } from '../../api/alerts.ts';
import { fetchSettings } from '../../api/settings.ts';
import { Button } from '../common/Button.tsx';
import { MarkdownRenderer } from '../common/MarkdownRenderer.tsx';
import { useServerTimezone } from '../../utils/hooks.ts';
import { IncidentStatusBadge, isFailedAiSummary } from './IncidentStatusBadge.tsx';
import { SilenceEventBadge, silenceCountLabel } from './SilenceEventBadge.tsx';
import { AiFollowUpThread } from '../ai/AiFollowUpThread.tsx';
import { AiModelSelector, useAiModelSelection } from '../ai/AiModelSelector.tsx';
import { DEFAULT_SYSTEM_PROMPT, buildFullEnvelope } from '../../utils/aiPrompt.ts';
import {
  isMaintenanceItem,
  maintenanceEndLabel,
  maintenanceTypeLabel,
  MAINTENANCE_RULE_NAME,
} from '../../utils/maintenanceHistory.ts';
import { cleanIsoString, formatLocalTimestamp } from '../../utils/formatters.ts';
import { CopyButton } from '../common/CopyButton.tsx';
import { TokenUsage } from '../ai/TokenUsage.tsx';
import { Tooltip } from '../common/Tooltip.tsx';

const CONSOLE_MARGIN_MS = 60 * 1000;

/**
 * Console URL for the logs around a rule alert: from the trigger time minus the larger of 1 minute and
 * the rule window (so every log the rule counted is included), to 1 minute after it. Times are UTC ISO
 * strings, the format parseFiltersFromUrl reads. When the alert recorded the log that triggered it,
 * `focus` makes the Console scroll to that log and highlight it.
 * Returns null when the trigger time cannot be read.
 */
export function buildIncidentConsoleUrl(
  item: AlertHistoryItem,
  ruleWindowSeconds?: number | null,
  sameAppOnly: boolean = false
): string | null {
  if (!item.triggered_at) return null;
  const triggeredMs = new Date(cleanIsoString(item.triggered_at)).getTime();
  if (Number.isNaN(triggeredMs)) return null;
  const windowMs = ruleWindowSeconds && ruleWindowSeconds > 0 ? ruleWindowSeconds * 1000 : 0;
  const params = new URLSearchParams();
  if (item.source_alias) params.set('source', item.source_alias);
  if ((sameAppOnly || !item.source_alias) && item.app_name) params.set('app', item.app_name);
  params.set('time', new Date(triggeredMs - Math.max(CONSOLE_MARGIN_MS, windowMs)).toISOString());
  params.set('to', new Date(triggeredMs + CONSOLE_MARGIN_MS).toISOString());
  if (item.sample_log_id) params.set('focus', String(item.sample_log_id));
  return `/?${params.toString()}`;
}

/** A plain click switches to the Console in place; a modified click (new tab or window) is left to the browser. */
function openInConsole(e: React.MouseEvent<HTMLAnchorElement>, url: string) {
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
  e.preventDefault();
  window.history.pushState(null, '', url);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

interface IncidentHistoryDetailProps {
  item: AlertHistoryItem;
  channelName?: string;
  /** Window of the rule that fired, when that rule is loaded; widens the Console range for long windows. */
  ruleWindowSeconds?: number | null;
  /** Whether AI features are switched on in Settings (Retry analysis stays off when AI is off). */
  aiEnabled?: boolean;
  /** Called with the updated history record after a retry finishes (or updates its failure note). */
  onItemUpdated?: (item: AlertHistoryItem) => void;
}

export const IncidentHistoryDetail: React.FC<IncidentHistoryDetailProps> = ({
  item,
  channelName,
  ruleWindowSeconds,
  aiEnabled = true,
  onItemUpdated,
}) => {
  const [showPromptDetails, setShowPromptDetails] = useState<boolean>(false);
  const [promptViewMode, setPromptViewMode] = useState<'analysis' | 'full'>('analysis');
  const [showFollowUp, setShowFollowUp] = useState<boolean>(false);
  const [followUpOpened, setFollowUpOpened] = useState<boolean>(false);
  const [isRetrying, setIsRetrying] = useState<boolean>(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [retryPartialNote, setRetryPartialNote] = useState<string | null>(null);
  const activeItemIdRef = useRef<number>(item.id);
  const mountedRef = useRef<boolean>(true);
  const serverTimezone = useServerTimezone();
  const modelSelection = useAiModelSelection();
  const {
    initialize: initModelSelection,
    reset: resetModelSelection,
    cancelInFlight: cancelModelSelection,
  } = modelSelection;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      cancelModelSelection();
    };
  }, [cancelModelSelection]);

  useEffect(() => {
    activeItemIdRef.current = item.id;
    setIsRetrying(false);
    setRetryError(null);
    setRetryPartialNote(null);
    resetModelSelection();
  }, [item.id, resetModelSelection]);

  const isDigest = item.rule_name === 'Daily Digest';
  const isOnDemand = !isDigest && !item.rule_id && (item.rule_name === 'On-Demand Analysis' || Boolean(item.ai_audit_id && !item.sample_log));
  const isAiAlert = !isOnDemand && !isDigest && Boolean(item.ai_enrichment);
  const isFailed = Boolean(item.ai_enrichment && isFailedAiSummary(item.incident_summary));

  const displayTarget = isDigest
    ? 'Daily Digest'
    : isOnDemand
    ? (item.source_alias && item.app_name ? `${item.source_alias} • ${item.app_name}` : item.source_alias || item.app_name || 'On-Demand Analysis')
    : item.rule_name;

  const countLabel = item.event
    ? silenceCountLabel(item)
    : isDigest
    ? `${item.trigger_count.toLocaleString()} matching logs`
    : isOnDemand
    ? `${item.trigger_count} log${item.trigger_count === 1 ? '' : 's'}`
    : `${item.trigger_count} matching event${item.trigger_count === 1 ? '' : 's'}`;

  const canFollowUp = Boolean(item.ai_audit_id) && !isFailed;

  // Rule alerts only: Daily Digest and On-Demand items have no rule window to open, and a
  // quiet-source rule's row has no triggering log (its window may be days long)
  const isRuleAlert = !isDigest && !isOnDemand && !item.event;
  const canRetryAi = isFailed && isRuleAlert && item.rule_id !== null;
  const consoleUrl = isRuleAlert ? buildIncidentConsoleUrl(item, ruleWindowSeconds) : null;
  const sameAppConsoleUrl =
    consoleUrl && item.source_alias && item.app_name ? buildIncidentConsoleUrl(item, ruleWindowSeconds, true) : null;

  useEffect(() => {
    if (!canRetryAi || !aiEnabled) return;
    let cancelled = false;
    fetchSettings()
      .then((settRes) => {
        if (!cancelled) {
          initModelSelection(settRes, undefined, { fetchModels: false });
        }
      })
      .catch(() => {
        // Keep the retry button working with server defaults if Settings could not be read
      });
    return () => {
      cancelled = true;
    };
  }, [item.id, canRetryAi, aiEnabled, initModelSelection]);

  const handleRetryAi = async () => {
    if (!canRetryAi || !aiEnabled || isRetrying || modelSelection.isMissingKey) return;
    const targetId = item.id;
    setIsRetrying(true);
    setRetryError(null);
    setRetryPartialNote(null);
    try {
      const overrides = modelSelection.hasOverride
        ? {
            provider: modelSelection.provider,
            model: modelSelection.model.trim() || undefined,
          }
        : undefined;
      const res = await retryAlertHistoryAi(targetId, overrides);
      if (!mountedRef.current || activeItemIdRef.current !== targetId) return;
      if (res.logs_found < res.logs_expected) {
        setRetryPartialNote(
          `Found ${res.logs_found.toLocaleString()} of ${res.logs_expected.toLocaleString()} triggering logs in storage (older logs may have been removed by retention).`
        );
      }
      onItemUpdated?.(res.item);
    } catch (err: any) {
      if (!mountedRef.current || activeItemIdRef.current !== targetId) return;
      setRetryError(err?.message || 'Failed to retry AI analysis.');
      // Refresh the record so any updated failure note written by the server shows right away
      try {
        const refreshed = await fetchAlertHistoryItem(targetId);
        if (mountedRef.current && activeItemIdRef.current === targetId) {
          onItemUpdated?.(refreshed);
        }
      } catch {
        // Keep the error banner above; the record stays as it was
      }
    } finally {
      if (mountedRef.current && activeItemIdRef.current === targetId) {
        setIsRetrying(false);
      }
    }
  };

  const toggleFollowUp = () => {
    setFollowUpOpened(true);
    setShowFollowUp(!showFollowUp);
  };

  const cleanUserContext = item.user_context && !item.user_context.toLowerCase().startsWith('alert rule:')
    ? item.user_context
    : null;

  const promptToCopy = () => {
    if (!item.prompt_sent) return '';
    return promptViewMode === 'full'
      ? buildFullEnvelope(item.system_prompt || DEFAULT_SYSTEM_PROMPT, item.prompt_sent)
      : item.prompt_sent;
  };

  const displaySummary = useMemo(() => {
    if (!item.incident_summary) return '';
    if (isDigest) {
      return item.incident_summary
        .replace(/\n*\[Link to LogShed[^\]]*\]\([^)]+\)/gi, '')
        .trim();
    }
    return item.incident_summary;
  }, [item.incident_summary, isDigest]);

  if (isMaintenanceItem(item)) {
    const inProgress = !item.maintenance_ended_at;
    const rows: { label: string; value: string }[] = [
      { label: 'Start', value: formatLocalTimestamp(item.maintenance_started_at || item.triggered_at, true, serverTimezone) },
      {
        label: item.maintenance_end_reason === 'terminated' ? 'Ended early at' : 'End',
        value: item.maintenance_ended_at ? formatLocalTimestamp(item.maintenance_ended_at, true, serverTimezone) : 'In progress',
      },
      { label: 'Trigger', value: item.maintenance_trigger || 'Unknown' },
      { label: 'Type', value: maintenanceTypeLabel(item.maintenance_type) },
      { label: 'Target app', value: item.maintenance_target_app || 'All apps' },
      { label: 'Target host', value: item.maintenance_target_host || 'All hosts' },
    ];

    return (
      <div className="space-y-4 font-sans text-xs" data-testid="maintenance-detail">
        <div className="bg-canvas p-4 rounded-lg border border-line space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <Wrench className="w-4 h-4 text-accent-400 shrink-0" />
            <span className="font-semibold text-fg-strong font-mono text-xs">{MAINTENANCE_RULE_NAME}</span>
            <span
              className={`inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium border shrink-0 ${
                inProgress
                  ? 'text-success-300 bg-success-950/60 border-success-800/60'
                  : 'text-fg-soft bg-raised border-line-hover'
              }`}
            >
              {maintenanceEndLabel(item)}
            </span>
          </div>
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2 pt-2.5 border-t border-line-subtle text-[11px] font-mono">
            {rows.map((row) => (
              <div key={row.label} className="flex items-center justify-between gap-3">
                <dt className="text-fg-muted text-[10px] uppercase font-semibold">{row.label}</dt>
                <dd className="text-fg text-right break-all">{row.value}</dd>
              </div>
            ))}
          </dl>
        </div>
        <p className="text-fg-muted text-[11px]">
          {item.maintenance_type === 'drop_errors'
            ? 'This pre-1.5.0 window silenced alerts and dropped error logs while it ran.'
            : item.maintenance_target_app || item.maintenance_target_host
              ? 'Logs were stored normally during this window. Since LogShed 1.4.0, logs from its target count towards no alert rule while it runs; other alerts are sent.'
              : 'Logs were stored normally during this window. Only alert notifications were silenced.'}
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-4 font-sans text-xs">
      {/* Header Info Card */}
      <div className="bg-canvas p-4 rounded-lg border border-line space-y-3">
        {/* Row 1: Target / Title, Type Badge & Timestamp */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            {isDigest ? (
              <Calendar className="w-4 h-4 text-highlight-400 shrink-0" />
            ) : isOnDemand ? (
              <Brain className="w-4 h-4 text-accent-400 shrink-0" />
            ) : isAiAlert ? (
              <Zap className="w-4 h-4 text-warning-400 shrink-0" />
            ) : (
              <Bell className="w-4 h-4 text-fg-muted shrink-0" />
            )}
            <span className="font-semibold text-fg-strong font-mono text-xs truncate">
              {displayTarget}
            </span>
            <span className="text-fg-muted text-[11px] shrink-0 font-mono">
              ({countLabel})
            </span>
            {isDigest ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-sans font-medium text-highlight-400 bg-highlight-950/60 border border-highlight-800/60 shrink-0">
                <Calendar className="w-2.5 h-2.5 text-highlight-400 shrink-0" />
                Daily Digest
              </span>
            ) : item.event ? (
              <SilenceEventBadge event={item.event} />
            ) : isOnDemand ? (
              <span className="inline-flex items-center px-1.5 py-0.5 rounded-sm text-[10px] font-sans font-medium text-accent-400 bg-accent-950/60 border border-accent-800/60 shrink-0">
                On-Demand
              </span>
            ) : isAiAlert ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-sans font-medium text-warning-400 bg-warning-950/60 border border-warning-800/60 shrink-0">
                <Zap className="w-2.5 h-2.5 text-warning-400 shrink-0" />
                AI Alert
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-sans font-medium text-fg-soft bg-raised border border-line-hover shrink-0">
                Alert
              </span>
            )}
          </div>
          <span className="font-mono text-[11px] text-fg-muted shrink-0">
            {formatLocalTimestamp(item.triggered_at, true, serverTimezone)}
          </span>
        </div>

        {/* Row 2: Secondary Context / Channel / Status */}
        <div className="flex flex-wrap items-center justify-between pt-2.5 border-t border-line-subtle text-[11px] font-mono gap-2">
          <div className="flex flex-wrap items-center gap-2">
            {item.ai_model && (
              <div className="flex items-center gap-1.5 bg-surface border border-line px-2 py-0.5 rounded-sm text-fg-soft">
                <span className="text-fg-muted text-[10px] uppercase font-semibold">Model:</span>
                <span className="text-accent-400 font-medium">{item.ai_model}</span>
              </div>
            )}
            {channelName && (
              <div className="flex items-center gap-1.5 bg-surface border border-line px-2 py-0.5 rounded-sm text-fg-soft">
                <span className="text-fg-muted text-[10px] uppercase font-semibold">Target:</span>
                <span className="text-fg font-medium">{channelName}</span>
              </div>
            )}
            {!isOnDemand && !isDigest && (item.source_alias || item.app_name) && (
              <div className="flex items-center gap-1.5 bg-surface border border-line px-2 py-0.5 rounded-sm text-fg-soft">
                <span className="text-fg-muted text-[10px] uppercase font-semibold">Source:</span>
                <span className="text-fg font-medium">
                  {[item.source_alias, item.app_name].filter(Boolean).join(' • ')}
                </span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            {/* "Triggered" says nothing of logs arriving again */}
            {item.event !== 'recovery' && (
              <IncidentStatusBadge
                aiEnrichment={item.ai_enrichment}
                incidentSummary={item.incident_summary}
              />
            )}
          </div>
        </div>

        {/* Row: Open the Console around this alert (host-wide, or the same app only) */}
        {consoleUrl && (
          <div className="flex flex-wrap items-center gap-3 pt-2.5 border-t border-line-subtle text-[11px]">
            <Tooltip content={`Show logs${
                item.source_alias ? ` from ${item.source_alias}` : item.app_name ? ` from ${item.app_name}` : ''
              } around the time this alert fired`}>
              <a
                href={consoleUrl}
                onClick={(e) => openInConsole(e, consoleUrl)}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 bg-raised hover:bg-raised-strong text-fg border border-line-strong rounded-sm transition font-medium cursor-pointer"
              >
                <Radio className="w-3.5 h-3.5 text-accent-400" />
                <span>Inspect in Console</span>
              </a>
            </Tooltip>
            {sameAppConsoleUrl && (
              <Tooltip content={`Show only ${item.app_name} logs around the time this alert fired`}>
                <a
                  href={sameAppConsoleUrl}
                  onClick={(e) => openInConsole(e, sameAppConsoleUrl)}
                  className="text-accent-400 hover:text-accent-300 hover:underline font-medium cursor-pointer"
                >
                  Same app only
                </a>
              </Tooltip>
            )}
          </div>
        )}

        {/* Row 3: Token Breakdown Pills (when available) */}
        {item.tokens_used !== undefined && item.tokens_used !== null && item.tokens_used > 0 && (
          <div className="flex flex-wrap items-center justify-between pt-2 border-t border-line-subtle text-[11px] font-mono gap-2">
            <span className="text-fg-muted text-[10px] uppercase font-semibold">Tokens:</span>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-fg-soft">
                Total: <span className="text-fg-strong font-semibold">{item.tokens_used.toLocaleString()}</span>
              </span>
              <TokenUsage tokensIn={item.tokens_in} tokensOut={item.tokens_out} tokensThoughts={item.tokens_thoughts} />
            </div>
          </div>
        )}
      </div>

      {/* Operator Context Banner */}
      {cleanUserContext && (
        <div className="bg-surface border border-line p-3 rounded-lg text-xs space-y-1">
          <div className="font-semibold text-fg-soft uppercase tracking-wider text-[10px]">
            Operator Context:
          </div>
          <div className="text-fg leading-relaxed font-sans">
            {cleanUserContext}
          </div>
        </div>
      )}

      {/* Advisory Notice Banner for AI Analyses */}
      {item.ai_enrichment && (
        <div className="p-3 bg-warning-950/30 border border-warning-800/50 rounded-lg flex items-start gap-2 text-warning-200/90 text-xs leading-relaxed">
          <Info className="w-4 h-4 text-warning-400 shrink-0 mt-0.5" />
          <span>
            AI root-cause analyses and remediation commands are advisory only. Always verify proposed commands and configurations before executing on systems. API calls consume tokens billed to your provider.
          </span>
        </div>
      )}

      {/* Partial-log note after a successful retry when retention pruned some logs */}
      {retryPartialNote && !isFailed && (
        <div className="p-3 bg-info-950/30 border border-info-800/50 rounded-lg flex items-start gap-2 text-info-300 text-xs leading-relaxed">
          <Info className="w-4 h-4 text-info-300 shrink-0 mt-0.5" />
          <span>{retryPartialNote}</span>
        </div>
      )}

      {/* Rendered Full Diagnosis / Incident Summary Card */}
      {(item.incident_summary || canRetryAi) && (
        <div className="bg-canvas p-4 rounded-lg border border-line">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
            <h3
              className={`text-[11px] font-semibold uppercase tracking-wider flex items-center gap-1.5 ${
                isFailed ? 'text-danger-400' : 'text-accent-400'
              }`}
            >
              {isFailed ? (
                <>
                  <AlertCircle className="w-3.5 h-3.5 text-danger-400" />
                  Failure Details
                </>
              ) : isDigest ? (
                <>
                  <Calendar className="w-3.5 h-3.5 text-highlight-400" />
                  Daily Digest Rollup Report
                </>
              ) : item.event === 'silence' ? (
                <>
                  <Hourglass className="w-3.5 h-3.5 text-warning-400" />
                  Sources Sending No Logs
                </>
              ) : item.event === 'recovery' ? (
                <>
                  <CheckCircle2 className="w-3.5 h-3.5 text-success-400" />
                  Sources Sending Logs Again
                </>
              ) : (
                <>
                  <Sparkles className="w-3.5 h-3.5 text-accent-400" />
                  AI Incident Diagnosis & Remediation
                </>
              )}
            </h3>

            {canRetryAi && (
              <Button
                variant="secondary"
                size="sm"
                onClick={handleRetryAi}
                disabled={!aiEnabled || isRetrying || modelSelection.isMissingKey}
                icon={<RefreshCw className={`w-3.5 h-3.5 ${isRetrying ? 'animate-spin' : ''}`} />}
              >
                {isRetrying ? 'Retrying...' : 'Retry analysis'}
              </Button>
            )}
          </div>

          {canRetryAi && !aiEnabled && (
            <p className="text-[11px] text-fg-muted mb-2">
              AI features are disabled in Settings. Enable AI to retry this analysis.
            </p>
          )}

          {isFailed && isRuleAlert && item.rule_id === null && (
            <p className="text-[11px] text-fg-muted mb-2">
              The alert rule was deleted, so this analysis cannot be retried.
            </p>
          )}

          {retryError && (
            <div
              role="alert"
              className="mb-2.5 p-2.5 bg-danger-950/60 border border-danger-800 rounded-sm flex items-start gap-2 text-xs text-danger-300"
            >
              <AlertCircle className="w-3.5 h-3.5 text-danger-400 shrink-0 mt-0.5" />
              <span>{retryError}</span>
            </div>
          )}

          {isFailed ? (
            <>
              <div className="p-3 bg-danger-950/30 border border-danger-900/60 rounded-sm text-xs text-danger-300 leading-relaxed font-mono whitespace-pre-wrap">
                {item.incident_summary || 'AI analysis failed.'}
              </div>
              {canRetryAi && aiEnabled && (
                <div className="mt-3">
                  <AiModelSelector
                    selection={modelSelection}
                    disabled={isRetrying}
                  />
                </div>
              )}
            </>
          ) : (
            <MarkdownRenderer content={displaySummary} />
          )}
        </div>
      )}

      {/* Expandable Follow-up Discussion (messages load on first expand) */}
      {canFollowUp && (
        <div className="border border-line rounded-lg overflow-hidden bg-canvas">
          <button
            type="button"
            onClick={toggleFollowUp}
            aria-expanded={showFollowUp}
            className="w-full flex items-center justify-between p-3 bg-surface hover:bg-surface-hover transition text-left cursor-pointer"
          >
            <div className="flex items-center gap-2">
              {showFollowUp ? (
                <ChevronDown className="w-4 h-4 text-fg-muted" />
              ) : (
                <ChevronRight className="w-4 h-4 text-fg-muted" />
              )}
              <MessageSquare className="w-3.5 h-3.5 text-accent-400" />
              <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider">
                Follow-up Discussion
              </span>
            </div>
            <span className="text-[11px] text-fg-muted font-mono">
              {showFollowUp ? 'Hide' : 'Expand'}
            </span>
          </button>

          {followUpOpened && (
            <div className={`border-t border-line p-3 ${showFollowUp ? '' : 'hidden'}`}>
              <AiFollowUpThread auditId={item.ai_audit_id!} />
            </div>
          )}
        </div>
      )}

      {/* Expandable Prompt & Redacted Logs Card */}
      {item.prompt_sent && (
        <div className="border border-line rounded-lg overflow-hidden bg-canvas">
          <button
            type="button"
            onClick={() => setShowPromptDetails(!showPromptDetails)}
            className="w-full flex items-center justify-between p-3 bg-surface hover:bg-surface-hover transition text-left cursor-pointer"
          >
            <div className="flex items-center gap-2">
              {showPromptDetails ? (
                <ChevronDown className="w-4 h-4 text-fg-muted" />
              ) : (
                <ChevronRight className="w-4 h-4 text-fg-muted" />
              )}
              <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider">
                View Submitted Logs & Prompt
              </span>
            </div>
            <span className="text-[11px] text-fg-muted font-mono">
              {showPromptDetails ? 'Hide' : 'Expand'}
            </span>
          </button>

          {showPromptDetails && (
            <div className="border-t border-line bg-canvas">
              <div className="p-2.5 px-3 bg-surface/60 border-b border-line-subtle flex items-center justify-between gap-2">
                <div className="inline-flex rounded-md p-0.5 bg-canvas border border-line text-[11px]">
                  <button
                    type="button"
                    onClick={() => setPromptViewMode('analysis')}
                    className={`px-2 py-0.5 rounded transition cursor-pointer ${
                      promptViewMode === 'analysis'
                        ? 'bg-accent-700 text-on-fill font-medium'
                        : 'text-fg-muted hover:text-fg'
                    }`}
                  >
                    Analysis Prompt
                  </button>
                  <button
                    type="button"
                    onClick={() => setPromptViewMode('full')}
                    className={`px-2 py-0.5 rounded transition cursor-pointer ${
                      promptViewMode === 'full'
                        ? 'bg-accent-700 text-on-fill font-medium'
                        : 'text-fg-muted hover:text-fg'
                    }`}
                  >
                    Full LLM Prompt
                  </button>
                </div>

                <CopyButton
                  text={promptToCopy}
                  label="Copy Prompt"
                  title="Copy prompt"
                  className="shrink-0"
                />
              </div>

              <pre className="p-3 bg-canvas font-mono text-[11px] text-fg-soft overflow-x-auto whitespace-pre-wrap max-h-60 leading-relaxed selection:bg-accent-900/50">
                {promptViewMode === 'full'
                  ? buildFullEnvelope(item.system_prompt || DEFAULT_SYSTEM_PROMPT, item.prompt_sent)
                  : item.prompt_sent}
              </pre>
            </div>
          )}
        </div>
      )}

      {/* Triggering Log Snippet Card */}
      {!isDigest && item.sample_log && (
        <div className="border border-line rounded-lg overflow-hidden bg-canvas">
          <div className="flex items-center justify-between p-2.5 px-3 bg-surface border-b border-line gap-2">
            <div className="flex items-center gap-3 min-w-0">
              <h3 className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider">
                Triggering Log Snippet
              </h3>
              {consoleUrl && (
                <Tooltip content="Show the logs around this alert in the Console">
                  <a
                    href={consoleUrl}
                    onClick={(e) => openInConsole(e, consoleUrl)}
                    className="text-[11px] text-accent-400 hover:text-accent-300 hover:underline font-medium cursor-pointer shrink-0"
                  >
                    View in Console
                  </a>
                </Tooltip>
              )}
            </div>
            <CopyButton
              text={item.sample_log || ''}
              label="Copy Log"
              title="Copy triggering log"
              className="shrink-0"
            />
          </div>
          <pre className="p-3 bg-canvas font-mono text-[11px] text-fg-soft overflow-x-auto whitespace-pre-wrap max-h-48 leading-relaxed selection:bg-accent-900/50">
            {item.sample_log}
          </pre>
        </div>
      )}
    </div>
  );
};

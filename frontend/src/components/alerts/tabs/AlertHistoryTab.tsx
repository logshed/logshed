import React from 'react';
import {
  History,
  Trash2,
  CheckCircle2,
  Calendar,
  Brain,
  Zap,
  Bell,
  Wrench,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { AlertHistoryItem } from '../../../types.ts';
import { extractCleanSummary } from '../../../utils/summary.ts';
import { formatLocalTimestamp } from '../../../utils/formatters.ts';
import { useServerTimezone } from '../../../utils/hooks.ts';
import {
  isMaintenanceItem,
  maintenanceSummary,
  maintenanceTypeLabel,
  MAINTENANCE_RULE_NAME,
} from '../../../utils/maintenanceHistory.ts';
import { buttonClass } from '../../common/Button.tsx';
import { Card } from '../../common/Card.tsx';
import { isFailedAiSummary } from '../IncidentStatusBadge.tsx';
import { SilenceEventBadge, silenceCountLabel } from '../SilenceEventBadge.tsx';
import { Tooltip } from '../../common/Tooltip.tsx';
import { HelpTip } from '../../common/HelpTip.tsx';

function groupedBucketLabel(item: AlertHistoryItem): string | null {
  if (item.trigger_host && item.trigger_app) return `${item.trigger_host} / ${item.trigger_app}`;
  return item.trigger_host || item.trigger_app || null;
}

export interface AlertHistoryTabProps {
  historyItems: AlertHistoryItem[];
  historyTotal: number;
  isMobile: boolean;
  onClearAllHistory: () => void;
  onSelectHistoryItem: (item: AlertHistoryItem) => void;
  onDeleteHistoryItem: (item: AlertHistoryItem) => void;
  limit?: number;
  offset?: number;
  onPageChange?: (newOffset: number) => void;
  /** The log retention in days, which History follows; undefined until the settings have loaded. */
  retentionDays?: number;
}

export const AlertHistoryTab: React.FC<AlertHistoryTabProps> = ({
  historyItems,
  historyTotal,
  isMobile,
  onClearAllHistory,
  onSelectHistoryItem,
  onDeleteHistoryItem,
  limit = 50,
  offset = 0,
  onPageChange,
  retentionDays,
}) => {
  const serverTimezone = useServerTimezone();

  const currentPage = Math.floor(offset / limit) + 1;
  const totalPages = Math.max(1, Math.ceil(historyTotal / limit));
  const startItem = historyTotal === 0 ? 0 : offset + 1;
  const endItem = Math.min(offset + historyItems.length, historyTotal);

  return (
    <Card padding="flush">
      <div className="px-5 py-4 border-b border-line flex items-center justify-between">
        <div className="flex items-center gap-2">
          <h3 className="text-xs font-semibold text-fg-soft uppercase tracking-wider flex items-center gap-2">
            <History className="w-4 h-4 text-accent-500" />
            <span>History</span>
          </h3>
          <HelpTip topic="History">
            Past alerts, maintenance windows and AI analyses run on demand. Kept for the log retention period
            {retentionDays !== undefined ? ` (${retentionDays} ${retentionDays === 1 ? 'day' : 'days'})` : ''}.
          </HelpTip>
        </div>
        {historyItems.length > 0 && (
          <button
            type="button"
            onClick={onClearAllHistory}
            className={buttonClass('danger-soft', 'md')}
          >
            <Trash2 className="w-3 h-3" />
            <span>Clear All</span>
          </button>
        )}
      </div>

      {historyItems.length === 0 ? (
        <div className="p-10 text-center space-y-2">
          <CheckCircle2 className="w-8 h-8 text-success-400 mx-auto" />
          <p className="text-xs text-fg-soft font-medium">No history recorded yet.</p>
          <p className="text-xs text-fg-muted">
            Alerts and AI analyses appear here.
          </p>
        </div>
      ) : isMobile ? (
        /* Mobile Card View */
        <div className="divide-y divide-line-subtle">
          {historyItems.map((item) => {
            const isDigest = item.rule_name === 'Daily Digest';
            const isMaintenance = isMaintenanceItem(item);
            const isOnDemand = !isDigest && !item.rule_id && (item.rule_name === 'On-Demand Analysis' || Boolean(item.ai_audit_id && !item.sample_log));
            const isAiAlert = !isOnDemand && !isDigest && Boolean(item.ai_enrichment);
            const isAiFailed = isAiAlert && isFailedAiSummary(item.incident_summary);
            const bucketLabel = !isMaintenance && !isDigest && !isOnDemand ? groupedBucketLabel(item) : null;
            const displayTarget = isMaintenance
              ? MAINTENANCE_RULE_NAME
              : isDigest
              ? 'Daily Digest'
              : isOnDemand
              ? (item.source_alias && item.app_name ? `${item.source_alias} • ${item.app_name}` : item.source_alias || item.app_name || 'On-Demand')
              : bucketLabel
              ? `${item.rule_name} (${bucketLabel})`
              : item.rule_name;
            const summaryText = isMaintenance
              ? maintenanceSummary(item)
              : extractCleanSummary(item.incident_summary || item.sample_log || '');

            return (
              <div
                key={item.id}
                onClick={() => onSelectHistoryItem(item)}
                className="p-3.5 space-y-2 hover:bg-raised/40 transition cursor-pointer select-none"
              >
                {/* Line 1: Type Badge + Target & Timestamp */}
                <div className="flex items-center justify-between text-xs gap-2">
                  <div className="flex items-center gap-1.5 truncate">
                    {isMaintenance ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-accent-300 bg-accent-950/60 border border-accent-800/60 shrink-0">
                        <Wrench className="w-2.5 h-2.5 shrink-0" />
                        Maintenance
                      </span>
                    ) : item.event ? (
                      <SilenceEventBadge event={item.event} />
                    ) : isDigest ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-highlight-400 bg-highlight-950/60 border border-highlight-800/60 shrink-0">
                        <Calendar className="w-2.5 h-2.5 shrink-0" />
                        Daily Digest
                      </span>
                    ) : isOnDemand ? (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-accent-400 bg-accent-950/60 border border-accent-800/60 shrink-0">
                        <Brain className="w-2.5 h-2.5 shrink-0" />
                        On-Demand
                      </span>
                    ) : isAiAlert ? (
                      <span className="inline-flex items-center gap-1.5 shrink-0">
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-warning-400 bg-warning-950/60 border border-warning-800/60 shrink-0">
                          <Zap className="w-2.5 h-2.5 shrink-0" />
                          AI Alert
                        </span>
                        {isAiFailed && (
                          <Tooltip content="AI analysis failed">
                            <span
                              className="inline-block w-2 h-2 rounded-full bg-danger-500 shrink-0"
                              role="img"
                              aria-label="AI analysis failed"
                            />
                          </Tooltip>
                        )}
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-fg-soft bg-raised border border-line-hover shrink-0">
                        <Bell className="w-2.5 h-2.5 text-fg-muted shrink-0" />
                        Alert
                      </span>
                    )}
                    <span className="truncate font-sans font-semibold text-fg-strong">
                      {displayTarget}
                    </span>
                  </div>
                  <span className="text-[11px] text-fg-muted font-mono shrink-0">
                    {formatLocalTimestamp(item.triggered_at, true, serverTimezone)}
                  </span>
                </div>

                {/* Line 2: Clean Summary */}
                <div title={summaryText}
                  className="text-fg-soft text-xs line-clamp-2 leading-relaxed font-sans"
                >
                  {summaryText || '-'}
                </div>

                {/* Line 3: Model / Count + Actions */}
                <div className="flex items-center justify-between pt-1 text-[11px] text-fg-muted">
                  <div className="flex items-center gap-2">
                    {item.ai_model && (
                      <span className="bg-canvas border border-line px-1.5 py-0.5 rounded-sm text-[10px] text-fg-soft font-mono truncate max-w-[140px]">
                        {item.ai_model}
                      </span>
                    )}
                    <span className="bg-canvas border border-line px-1.5 py-0.5 rounded-sm text-[10px] text-fg-soft font-mono">
                      {isMaintenance
                        ? maintenanceTypeLabel(item.maintenance_type)
                        : item.event
                        ? silenceCountLabel(item)
                        : <>{item.trigger_count} {isDigest ? 'logs' : isOnDemand ? `log${item.trigger_count === 1 ? '' : 's'}` : `event${item.trigger_count === 1 ? '' : 's'}`}</>}
                    </span>
                  </div>
                  <div className="flex items-center gap-2 font-sans shrink-0" onClick={(e) => e.stopPropagation()}>
                    <button
                      type="button"
                      onClick={() => onSelectHistoryItem(item)}
                      className={buttonClass('soft', 'sm')}
                    >
                      View
                    </button>
                    <Tooltip content="Delete history record">
                      <button
                        type="button"
                        onClick={() => onDeleteHistoryItem(item)}
                        className="p-1 text-fg-muted hover:text-danger-400 hover:bg-danger-950/50 rounded-sm transition cursor-pointer"
                        aria-label={`Delete record ${item.id}`}
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </Tooltip>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        /* Desktop Table View */
        <div className="divide-y divide-line-subtle font-mono text-xs">
          <div className="grid grid-cols-[140px_110px_200px_1fr_95px] px-4 py-2 text-fg-muted font-medium text-xs font-sans bg-canvas/60 border-b border-line select-none">
            <div>Time</div>
            <div>Type</div>
            <div>Target / Rule</div>
            <div>Summary</div>
            <div className="text-right">Actions</div>
          </div>

          {historyItems.map((item) => {
            const isDigest = item.rule_name === 'Daily Digest';
            const isMaintenance = isMaintenanceItem(item);
            const isOnDemand = !isDigest && !item.rule_id && (item.rule_name === 'On-Demand Analysis' || Boolean(item.ai_audit_id && !item.sample_log));
            const isAiAlert = !isOnDemand && !isDigest && Boolean(item.ai_enrichment);
            const isAiFailed = isAiAlert && isFailedAiSummary(item.incident_summary);
            const bucketLabel = !isMaintenance && !isDigest && !isOnDemand ? groupedBucketLabel(item) : null;
            const displayTarget = isMaintenance
              ? MAINTENANCE_RULE_NAME
              : isDigest
              ? 'Daily Digest'
              : isOnDemand
              ? (item.source_alias && item.app_name ? `${item.source_alias} • ${item.app_name}` : item.source_alias || item.app_name || 'On-Demand')
              : bucketLabel
              ? `${item.rule_name} (${bucketLabel})`
              : item.rule_name;
            const summaryText = isMaintenance
              ? maintenanceSummary(item)
              : extractCleanSummary(item.incident_summary || item.sample_log || '');

            return (
              <div
                key={item.id}
                onClick={() => onSelectHistoryItem(item)}
                className="grid grid-cols-[140px_110px_200px_1fr_95px] px-4 py-2.5 items-center hover:bg-raised transition text-[11px] cursor-pointer group select-none"
              >
                <div className="text-fg-muted group-hover:text-fg-soft font-mono">
                  {formatLocalTimestamp(item.triggered_at, true, serverTimezone)}
                </div>
                <div>
                  {isMaintenance ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-accent-300 bg-accent-950/60 border border-accent-800/60 shrink-0">
                      <Wrench className="w-2.5 h-2.5 shrink-0" />
                      Maintenance
                    </span>
                  ) : item.event ? (
                    <SilenceEventBadge event={item.event} />
                  ) : isDigest ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-highlight-400 bg-highlight-950/60 border border-highlight-800/60">
                      <Calendar className="w-2.5 h-2.5 shrink-0" />
                      Daily Digest
                    </span>
                  ) : isOnDemand ? (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-accent-400 bg-accent-950/60 border border-accent-800/60">
                      <Brain className="w-2.5 h-2.5 shrink-0" />
                      On-Demand
                    </span>
                  ) : isAiAlert ? (
                    <span className="inline-flex items-center gap-1.5">
                      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-warning-400 bg-warning-950/60 border border-warning-800/60">
                        <Zap className="w-2.5 h-2.5 shrink-0" />
                        AI Alert
                      </span>
                      {isAiFailed && (
                        <Tooltip content="AI analysis failed">
                          <span
                            className="inline-block w-2 h-2 rounded-full bg-danger-500 shrink-0"
                            role="img"
                            aria-label="AI analysis failed"
                          />
                        </Tooltip>
                      )}
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-fg-soft bg-raised border border-line-hover">
                      <Bell className="w-2.5 h-2.5 text-fg-muted shrink-0" />
                      Alert
                    </span>
                  )}
                </div>
                <div title={displayTarget} className="truncate pr-2 font-sans font-medium text-fg">
                  {displayTarget}
                </div>
                <div title={summaryText}
                  className="text-fg-soft truncate pr-2 group-hover:text-fg-max font-sans text-xs"
                >
                  {summaryText || '-'}
                </div>
                <div className="flex items-center justify-end gap-1.5 font-sans" onClick={(e) => e.stopPropagation()}>
                  <Tooltip content="View details">
                    <button
                      type="button"
                      onClick={() => onSelectHistoryItem(item)}
                      className={buttonClass('soft', 'sm')}
                    >
                      View
                    </button>
                  </Tooltip>
                  <Tooltip content="Delete history record">
                    <button
                      type="button"
                      onClick={() => onDeleteHistoryItem(item)}
                      className="p-1 text-fg-muted hover:text-danger-400 hover:bg-danger-950/50 rounded-sm border border-transparent hover:border-danger-900/50 transition cursor-pointer"
                      aria-label={`Delete record ${item.id}`}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </Tooltip>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Pagination Footer */}
      {historyTotal > limit && onPageChange && (
        <div className="px-5 py-3 border-t border-line-subtle flex items-center justify-between text-xs text-fg-muted font-mono">
          <div>
            Showing {startItem} to {endItem} of {historyTotal} records
          </div>
          <div className="flex items-center gap-2">
            <Tooltip content="Previous page">
              <button
                type="button"
                disabled={offset <= 0}
                onClick={() => onPageChange(Math.max(0, offset - limit))}
                className="p-1.5 rounded-sm bg-raised hover:bg-raised-hover text-fg-soft disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
                aria-label="Previous page"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>
            </Tooltip>
            <span>
              Page {currentPage} of {totalPages}
            </span>
            <Tooltip content="Next page">
              <button
                type="button"
                disabled={offset + limit >= historyTotal}
                onClick={() => onPageChange(offset + limit)}
                className="p-1.5 rounded-sm bg-raised hover:bg-raised-hover text-fg-soft disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
                aria-label="Next page"
              >
                <ChevronRight className="w-4 h-4" />
              </button>
            </Tooltip>
          </div>
        </div>
      )}
    </Card>
  );
};

export default AlertHistoryTab;

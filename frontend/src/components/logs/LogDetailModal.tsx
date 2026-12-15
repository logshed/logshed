import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Sparkles, Plus, Edit2, Layers, Terminal, FilterX, Trash2, AlertTriangle, RefreshCw, AlertCircle, ChevronUp, ChevronDown, BellPlus, ArrowDownUp } from 'lucide-react';
import { LogEntry, DockerEndpoint } from '../../types.ts';
import { fetchLogContext, deleteSingleLog } from '../../api/logs.ts';
import { matchSeverityRule } from '../../api/severityRules.ts';
import { CreateRuleMenu, type CreateRuleOption } from './CreateRuleMenu.tsx';
import { SeverityBadge } from '../common/SeverityBadge.tsx';
import { severityName } from '../../utils/severityLabels.ts';
import { SlideOver } from '../common/SlideOver.tsx';
import { HostName } from './HostName.tsx';
import { ReportedHostNote } from './ReportedHostNote.tsx';
import { stripAnsi, cleanLogMessageForDisplay, formatLocalTimestamp, formatFullTimestamp, formatUtcOffset } from '../../utils/formatters.ts';
import { getCachedServerTimezone } from '../../api/settings.ts';
import { CopyButton } from '../common/CopyButton.tsx';
import { Button, RowButton } from '../common/Button.tsx';
import { JsonTree } from './JsonTree.tsx';
import { parseJsonMessage } from '../../utils/jsonMessage.ts';
import { Checkbox } from '../common/Field.tsx';
import { Tooltip } from '../common/Tooltip.tsx';

interface LogDetailModalProps {
  log: LogEntry | null;
  isOpen: boolean;
  onClose: () => void;
  onExplainWithAi: (log: LogEntry, contextLogs?: LogEntry[]) => void;
  onInspectWithContext?: (logs: LogEntry[]) => void;
  onAddAlias?: (ip: string) => void;
  onEditDockerHost?: (endpointId: number) => void;
  onManageDeletedDockerHost?: (info: { name: string; ip: string }) => void;
  dockerEndpoints?: DockerEndpoint[];
  /** Aliases of deleted or renamed Docker hosts; rows that carry one are container logs. */
  formerDockerAliases?: string[];
  isHostAliased?: boolean;
  /** Configured host aliases by address, for the note on a host name the device reported */
  hostAliases?: Record<string, string>;
  /** Saves a reported host name as its address's alias (the note's one-click button) */
  onMakeAlias?: (ip: string, name: string) => Promise<void>;
  onCreateDropRule?: (log: LogEntry) => void;
  /** Opens Rules & Operations with a new alert rule prefilled from this log. */
  onCreateAlertRule?: (log: LogEntry) => void;
  /**
   * Opens a severity rule for this log: the enabled rule that changed its severity (ruleId), or a new
   * rule filled in from the log when none did (ruleId null).
   */
  onSeverityRule?: (log: LogEntry, ruleId: number | null) => void;
  onDeleteLog?: (log: LogEntry) => void;
  /** Opens the newer log (the row above in the newest-first list). */
  onNavigateNewer?: () => void;
  /** Opens the older log (the row below in the newest-first list). */
  onNavigateOlder?: () => void;
  hasNewerLog?: boolean;
  hasOlderLog?: boolean;
  /**
   * Opens another log in the drawer, from a Surrounding Context row. With `logInList` false (the log is
   * not in the caller's list, so the caller cannot step from it), Newer and Older step through the
   * loaded context rows instead.
   */
  onInspectLog?: (log: LogEntry) => void;
  logInList?: boolean;
  timeZone?: string;
  /** AI on shows the AI actions in full; AI off keeps one muted "Explain with AI" entry. */
  aiEnabled?: boolean;
}

const AI_OFF_TITLE = 'AI features are turned off in Settings';

/** True when a key press comes from a text field or a scrolling box, where Up, Down, J and K keep their usual meaning. */
function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable || target.closest('[contenteditable]:not([contenteditable="false"])') !== null) return true;
  // The message, tree and raw boxes scroll with the arrow keys when focus is in them
  return target.closest('[data-arrow-scroll]') !== null;
}

// A timestamp that wraps only between its parts (after a space or the ISO "T"), never inside a number
const TimeParts: React.FC<{ text: string }> = ({ text }) => (
  <>
    {text.split(/(?<=[ T])/).map((part, i) => (
      <React.Fragment key={i}>
        {i > 0 && <wbr />}
        <span className="whitespace-nowrap">{part}</span>
      </React.Fragment>
    ))}
  </>
);

export const LogDetailModal: React.FC<LogDetailModalProps> = ({
  log,
  isOpen,
  onClose,
  onExplainWithAi,
  onInspectWithContext,
  onAddAlias,
  onEditDockerHost,
  onManageDeletedDockerHost,
  dockerEndpoints = [],
  formerDockerAliases = [],
  isHostAliased,
  hostAliases = {},
  onMakeAlias,
  onCreateDropRule,
  onCreateAlertRule,
  onSeverityRule,
  onDeleteLog,
  onNavigateNewer,
  onNavigateOlder,
  hasNewerLog,
  hasOlderLog,
  onInspectLog,
  logInList = true,
  timeZone,
  aiEnabled = false,
}) => {
  const effectiveTimezone = timeZone || getCachedServerTimezone();
  // Each timestamp gets the offset in force at its own moment, so the badge stays right across a clock change
  const offsetBadge = (ts?: string | null) => {
    const offset = formatUtcOffset(ts, effectiveTimezone);
    return offset ? `(${offset})` : '';
  };
  const hostIsAliased = Boolean(
    isHostAliased ?? (log && log.source_alias && log.source_alias !== log.source_ip && !log.host_self_reported)
  );
  const [contextLogs, setContextLogs] = useState<LogEntry[]>([]);
  const [isLoadingContext, setIsLoadingContext] = useState(false);
  const [contextError, setContextError] = useState<string | null>(null);
  const [showContext, setShowContext] = useState(false);
  const [sameAppOnly, setSameAppOnly] = useState(false);
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  // A JSON message shows as a tree or as text; the choice stays while the drawer steps between logs
  const [messageView, setMessageView] = useState<'tree' | 'text'>('tree');

  useEffect(() => {
    if (!isOpen) {
      setShowDeleteConfirm(false);
      setIsDeleting(false);
      setDeleteError(null);
      setMessageView('tree');
    }
  }, [isOpen]);

  // Up / K opens the newer log and Down / J the older one, like the list order (newest first).
  // The latest handlers sit in a ref so the listener is not re-bound on every parent render.
  const drawerBodyRef = useRef<HTMLDivElement>(null);

  // A log a severity rule rewrote offers that rule: day files keep the sent severity but not the rule,
  // so the server matches the current rules again. None found (deleted or changed since) offers a new rule.
  const [changedBy, setChangedBy] = useState<{ logId: LogEntry['id']; ruleId: number; name: string } | null>(null);
  const wasRewritten = Boolean(log && log.sent_severity != null && log.sent_severity !== log.severity);
  useEffect(() => {
    if (!isOpen || !log || !onSeverityRule || !wasRewritten || log.sent_severity == null) return;
    let cancelled = false;
    matchSeverityRule({
      source_alias: log.source_alias,
      source_ip: log.source_ip,
      app_name: log.app_name,
      message: log.message ?? '',
      sent_severity: log.sent_severity,
      severity: log.severity,
    })
      .then((res) => {
        if (!cancelled && res.rule_id != null) setChangedBy({ logId: log.id, ruleId: res.rule_id, name: res.rule_name ?? '' });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- looks the rule up once per log shown, not on each new callback
  }, [isOpen, log, wasRewritten]);
  const changingRule = changedBy && log && changedBy.logId === log.id ? changedBy : null;
  const navRef = useRef({ onNavigateNewer, onNavigateOlder, hasNewerLog, hasOlderLog });

  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      const isNewer = e.key === 'ArrowUp' || e.key === 'k';
      const isOlder = e.key === 'ArrowDown' || e.key === 'j';
      if (!isNewer && !isOlder) return;
      if (isEditableTarget(e.target)) return;
      // Another dialog opened on top of the drawer (for example Create Drop Rule) owns the keys
      const body = drawerBodyRef.current;
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'));
      if (dialogs.some((d) => !body || !d.contains(body))) return;
      const nav = navRef.current;
      if (isNewer && nav.hasNewerLog && nav.onNavigateNewer) {
        e.preventDefault();
        nav.onNavigateNewer();
      } else if (isOlder && nav.hasOlderLog && nav.onNavigateOlder) {
        e.preventDefault();
        nav.onNavigateOlder();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen]);

  const handleConfirmDelete = async () => {
    if (!log) return;
    try {
      setIsDeleting(true);
      setDeleteError(null);
      await deleteSingleLog(log.id);
      if (onDeleteLog) {
        onDeleteLog(log);
      }
      onClose();
    } catch (err: any) {
      setDeleteError(err.message || 'Failed to delete log entry.');
    } finally {
      setIsDeleting(false);
    }
  };

  const logId = log?.id;
  const keepContextFor = useRef<number | null>(null);
  useEffect(() => {
    if (!(isOpen && logId !== undefined && showContext)) return;
    let cancelled = false;
    // A log opened from a context row is in the rows shown: they stay while its own context loads
    if (keepContextFor.current === logId) keepContextFor.current = null;
    else setContextLogs([]);
    setContextError(null);
    setIsLoadingContext(true);
    fetchLogContext(logId, 10, sameAppOnly)
      .then((res) => {
        if (!cancelled) setContextLogs(res.logs);
      })
      .catch((err) => {
        console.error('Failed to load log context', err);
        if (!cancelled) setContextError('Could not load context');
      })
      .finally(() => {
        if (!cancelled) setIsLoadingContext(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen, logId, showContext, sameAppOnly]);

  // Transfer target log plus loaded surrounding context logs strictly respecting single-host constraint
  const targetAndContextLogs = useMemo(() => {
    if (!log) return [];
    const logMap = new Map<number, LogEntry>();
    logMap.set(log.id, log);
    for (const ctxLog of contextLogs) {
      if (ctxLog.source_alias === log.source_alias) {
        logMap.set(ctxLog.id, ctxLog);
      }
    }
    return Array.from(logMap.values()).sort((a, b) => {
      const cmp = a.timestamp.localeCompare(b.timestamp);
      return cmp !== 0 ? cmp : a.id - b.id;
    });
  }, [log, contextLogs]);

  // The API returns context oldest first; show it newest first, the same order as the log stream
  const contextLogsNewestFirst = useMemo(() => [...contextLogs].reverse(), [contextLogs]);

  const focusRowAfterInspect = useRef<number | null>(null);
  const contextListRef = useRef<HTMLDivElement>(null);

  // A log opened from a context row may not be in the caller's list; Newer and Older then step to the
  // rows next to it in the context shown (the same app only, when that box is ticked)
  const stepThroughContext = !logInList && Boolean(onInspectLog);
  const contextIndex = log ? contextLogsNewestFirst.findIndex((l) => l.id === log.id) : -1;
  const contextNewer = stepThroughContext && showContext && contextIndex > 0 ? contextLogsNewestFirst[contextIndex - 1] : null;
  const contextOlder =
    stepThroughContext && showContext && contextIndex >= 0 && contextIndex < contextLogsNewestFirst.length - 1
      ? contextLogsNewestFirst[contextIndex + 1]
      : null;
  // Focus moves to the opened log's row only when the row was used; Newer and Older keep their focus
  const inspectLog = (target: LogEntry, focusRow = false) => {
    focusRowAfterInspect.current = focusRow ? target.id : null;
    keepContextFor.current = target.id;
    onInspectLog?.(target);
  };
  const nav = stepThroughContext
    ? {
        onNavigateNewer: contextNewer ? () => inspectLog(contextNewer) : undefined,
        onNavigateOlder: contextOlder ? () => inspectLog(contextOlder) : undefined,
        hasNewerLog: Boolean(contextNewer),
        hasOlderLog: Boolean(contextOlder),
      }
    : { onNavigateNewer, onNavigateOlder, hasNewerLog, hasOlderLog };
  navRef.current = nav;

  // The row clicked becomes the drawer's log, so its button goes; focus moves to that row (now the
  // highlighted one), which stays in place while the new log's context loads
  useEffect(() => {
    const id = focusRowAfterInspect.current;
    if (id === null || log?.id !== id) return;
    focusRowAfterInspect.current = null;
    contextListRef.current?.querySelector<HTMLElement>(`[data-log-id="${id}"]`)?.focus({ preventScroll: true });
  }, [log?.id]);

  const handleContextRowClick = (ctxLog: LogEntry) => (e: React.MouseEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('button, a')) return;
    const selection = window.getSelection?.();
    if (selection && !selection.isCollapsed && selection.toString().length > 0) return;
    inspectLog(ctxLog, true);
  };

  const handleInspectTargetAndContext = () => {
    if (!log || targetAndContextLogs.length === 0) return;
    if (onInspectWithContext) {
      onInspectWithContext(targetAndContextLogs);
    } else {
      onExplainWithAi(log, targetAndContextLogs);
    }
  };

  // The source kind says which collector stored the log; logs stored before 1.4.0 have none, and
  // their raw text tells a syslog packet apart
  const isSyslogRaw = useMemo(() => {
    if (log?.source_kind) return log.source_kind === 'syslog';
    if (!log?.raw) return false;
    return /^<\d{1,3}>/.test(log.raw);
  }, [log]);

  // Docker rows share source_ip with syslog and HTTP-ingested rows from the same machine, so
  // they are told apart by source_alias (matched exactly, as the backend does) or by the
  // reserved source_ip "docker" - never by facility, which HTTP ingest also defaults to 1
  const matchedDockerEndpoint = useMemo(() => {
    if (!log || isSyslogRaw) return null;
    if (log.source_kind && log.source_kind !== 'docker') return null;
    const endpoints = dockerEndpoints || [];

    // 1. Match on source_alias
    if (log.source_alias) {
      const match = endpoints.find((ep) => ep.source_alias === log.source_alias);
      if (match) return match;
    }

    // 2. Local Docker match
    if (log.source_ip === 'docker') {
      const localMatch = endpoints.find(
        (ep) => ep.id === 1 || ep.url.includes('docker.sock')
      );
      if (localMatch) return localMatch;
    }

    return null;
  }, [log, isSyslogRaw, dockerEndpoints]);

  // A Docker host that is no longer configured: the reserved source_ip "docker", or the alias of a
  // deleted or renamed host (remote hosts log under their address, which syslog senders share)
  const isDeletedDockerHost = useMemo(() => {
    if (!log || isSyslogRaw || matchedDockerEndpoint) return false;
    if (log.source_kind) return log.source_kind === 'docker';
    return log.source_ip === 'docker' || (Boolean(log.source_alias) && formerDockerAliases.includes(log.source_alias));
  }, [log, isSyslogRaw, matchedDockerEndpoint, formerDockerAliases]);

  const isDockerSource = Boolean(matchedDockerEndpoint || isDeletedDockerHost);
  // HTTP-ingested logs have neither a syslog packet nor container output as their raw text
  const rawLabel = isDockerSource ? 'Raw Container Output' : isSyslogRaw ? 'Raw Syslog Packet' : 'Raw Log Record';
  // Match the Console rows: trim redundant leading level or timestamp prefixes here while the
  // Raw box directly below shows the unparsed record (including leading level words search matched)
  const cleanedPayload = cleanLogMessageForDisplay(log?.message || '');
  const jsonMessage = useMemo(() => parseJsonMessage(cleanedPayload), [cleanedPayload]);
  const showTree = jsonMessage !== null && messageView === 'tree';

  if (!log) return null;

  // Only the rule types the place that opened the drawer offers
  const ruleOptions: CreateRuleOption[] = [];
  if (onCreateDropRule) {
    ruleOptions.push({
      key: 'drop',
      label: 'Drop Rule',
      description: 'Stop storing lines like this one.',
      icon: <FilterX className="w-3.5 h-3.5 text-accent-400" />,
      onSelect: () => onCreateDropRule(log),
    });
  }
  if (onCreateAlertRule) {
    ruleOptions.push({
      key: 'alert',
      label: 'Alert Rule',
      description: 'Get notified about this app, with this log to pick a pattern from.',
      icon: <BellPlus className="w-3.5 h-3.5 text-accent-400" />,
      onSelect: () => onCreateAlertRule(log),
    });
  }
  if (onSeverityRule) {
    ruleOptions.push(
      changingRule
        ? {
            key: 'severity',
            label: 'Modify Severity Rule',
            description: changingRule.name
              ? `Edit "${changingRule.name}", which gave this line its severity.`
              : 'Edit the rule that gave this line its severity.',
            icon: <Edit2 className="w-3.5 h-3.5 text-accent-400" />,
            onSelect: () => onSeverityRule(log, changingRule.ruleId),
          }
        : {
            key: 'severity',
            label: 'Severity Rule',
            description: 'Store lines like this one with another severity.',
            icon: <ArrowDownUp className="w-3.5 h-3.5 text-accent-400" />,
            onSelect: () => onSeverityRule(log, null),
          },
    );
  }

  return (
    <SlideOver
      isOpen={isOpen}
      onClose={onClose}
      title={`Log Record #${log.id} - ${log.source_alias}`}
      subtitle={
        (onNavigateNewer || onNavigateOlder) ? (
          <div className="flex items-center gap-1.5 pt-0.5">
            <Button
              variant="secondary"
              size="sm"
              onClick={nav.onNavigateNewer}
              disabled={!nav.hasNewerLog}
              title="Newer log (Up or K)"
              aria-label="Newer log"
              icon={<ChevronUp className="w-3.5 h-3.5" />}
            >
              <span>Newer</span>
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={nav.onNavigateOlder}
              disabled={!nav.hasOlderLog}
              title="Older log (Down or J)"
              aria-label="Older log"
              icon={<ChevronDown className="w-3.5 h-3.5" />}
            >
              <span>Older</span>
            </Button>
          </div>
        ) : undefined
      }
      width="max-w-3xl"
    >
      {/* On phones the message comes right after the actions; the timestamps and codes move below the raw record */}
      <div ref={drawerBodyRef} className="flex flex-col gap-4 text-xs font-sans">
        {/* Action Header */}
        <div className="flex flex-wrap items-center justify-between gap-2 p-3 bg-canvas rounded-lg border border-line">
          <div className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={log.severity} />
            {log.sent_severity != null && log.sent_severity !== log.severity && (
              <Tooltip content="A severity rule changed the severity this line was sent with">
                <span data-testid="sent-severity" className="text-[11px] text-fg-muted">
                  Sent as {severityName(log.sent_severity)}
                </span>
              </Tooltip>
            )}
            <span className="font-mono text-fg-soft font-medium">{log.app_name}</span>
            <span className="text-fg-subtle">•</span>
            <span className="font-mono text-fg-muted">
              <HostName name={log.source_alias} selfReported={log.host_self_reported} />
            </span>
            {log.source_alias !== log.source_ip && <span className="text-fg-muted">({log.source_ip})</span>}
          </div>

          {/* Phones: two columns (the last action of an odd number spans both), with Explain with AI across both below them */}
          <div className="grid grid-cols-2 [&>:nth-last-child(2):nth-child(odd)]:col-span-2 sm:flex sm:flex-row sm:flex-wrap items-stretch sm:items-center gap-2 w-full sm:w-auto">
            {matchedDockerEndpoint && onEditDockerHost ? (
              <Button
                variant="secondary"
                onClick={() => {
                  onEditDockerHost(matchedDockerEndpoint.id);
                }}
                icon={<Edit2 className="w-3.5 h-3.5 text-accent-400" />}
              >
                <span>Edit Docker Host</span>
              </Button>
            ) : isDeletedDockerHost && onManageDeletedDockerHost ? (
              <Button
                variant="secondary"
                onClick={() => {
                  onManageDeletedDockerHost({
                    name: log.source_alias,
                    ip: log.source_ip,
                  });
                }}
                icon={<Edit2 className="w-3.5 h-3.5 text-accent-400" />}
              >
                <span>Configure Docker Host</span>
              </Button>
            ) : onAddAlias ? (
              hostIsAliased ? (
                <Button
                  variant="secondary"
                  onClick={() => {
                    onAddAlias(log.source_ip);
                  }}
                  icon={<Edit2 className="w-3.5 h-3.5 text-accent-400" />}
                >
                  <span>Modify Host Alias</span>
                </Button>
              ) : (
                <Button
                  variant="secondary"
                  onClick={() => {
                    onAddAlias(log.source_ip);
                  }}
                  icon={<Plus className="w-3.5 h-3.5 text-accent-400" />}
                >
                  <span>Add Host Alias</span>
                </Button>
              )
            ) : null}

            {ruleOptions.length > 0 && <CreateRuleMenu options={ruleOptions} />}

            {onDeleteLog && (
              <Button
                variant="secondary"
                onClick={() => setShowDeleteConfirm(!showDeleteConfirm)}
                title="Delete this log record permanently"
                icon={<Trash2 className="w-3.5 h-3.5 text-danger-400" />}
              >
                <span>Delete</span>
              </Button>
            )}

            {aiEnabled ? (
              <Button
                variant="primary"
                onClick={() => onExplainWithAi(log)}
                className="col-span-2"
                icon={<Sparkles className="w-3.5 h-3.5" />}
              >
                <span>Explain with AI</span>
              </Button>
            ) : (
              // Kept so AI stays discoverable: the AI modal explains how to turn it on
              <Button
                variant="secondary"
                onClick={() => onExplainWithAi(log)}
                title={AI_OFF_TITLE}
                className="col-span-2"
                icon={<Sparkles className="w-3.5 h-3.5 text-fg-subtle" />}
              >
                <span>Explain with AI</span>
              </Button>
            )}
          </div>
        </div>

        <ReportedHostNote
          log={log}
          hostAliases={hostAliases}
          dockerEndpoints={dockerEndpoints}
          onMakeAlias={
            onMakeAlias
              ? async (ip, name) => {
                  await onMakeAlias(ip, name);
                  onClose();
                }
              : undefined
          }
        />

        {/* Delete Confirmation Banner */}
        {showDeleteConfirm && (
          <div className="p-3 bg-danger-950/70 border border-danger-800 rounded-lg flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 text-xs text-danger-200">
            <div className="flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-danger-400 shrink-0" />
              <span>Permanently delete log record #{log.id}? This action cannot be reversed.</span>
            </div>
            <div className="flex items-center gap-2 self-end sm:self-auto">
              <Button
                variant="ghost"
                onClick={() => setShowDeleteConfirm(false)}
                disabled={isDeleting}
              >
                Cancel
              </Button>
              <Button
                variant="danger"
                onClick={handleConfirmDelete}
                disabled={isDeleting}
                icon={isDeleting ? <RefreshCw className="w-3 h-3 animate-spin" /> : <Trash2 className="w-3 h-3" />}
              >
                <span>Confirm Delete</span>
              </Button>
            </div>
          </div>
        )}

        {deleteError && (
          <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
            <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
            <span>{deleteError}</span>
          </div>
        )}


        {/* Structured Metadata Grid */}
        {/* The time cards take twice the width of the one-number cards, so a time fits on one line */}
        <div className="order-1 sm:order-0 grid grid-cols-1 sm:grid-cols-2 md:grid-cols-[2fr_2fr_1fr_1fr] gap-2">
          <div className="bg-canvas p-2.5 rounded-sm border border-line">
            <span className="text-[10px] uppercase font-semibold text-fg-muted block mb-1">
              Timestamp {offsetBadge(log.timestamp)}
            </span>
            <span className="font-mono text-fg text-xs select-all block">
              <TimeParts text={formatFullTimestamp(log.timestamp, effectiveTimezone)} />
            </span>
            <Tooltip content="Universal Coordinated Time stored in database">
              <span className="text-[11px] font-mono text-fg-muted select-all block mt-0.5">
                <TimeParts text={`UTC: ${log.timestamp}`} />
              </span>
            </Tooltip>
          </div>
          <div className="bg-canvas p-2.5 rounded-sm border border-line">
            <span className="text-[10px] uppercase font-semibold text-fg-muted block mb-1">
              Received At {offsetBadge(log.received_at)}
            </span>
            <span className="font-mono text-fg text-xs select-all block">
              <TimeParts text={formatFullTimestamp(log.received_at, effectiveTimezone)} />
            </span>
            <Tooltip content="Universal Coordinated Time stored in database">
              <span className="text-[11px] font-mono text-fg-muted select-all block mt-0.5">
                <TimeParts text={`UTC: ${log.received_at}`} />
              </span>
            </Tooltip>
          </div>
          <div className="bg-canvas p-2.5 rounded-sm border border-line">
            <span className="text-[10px] uppercase font-semibold text-fg-muted block mb-1">Facility</span>
            <span className="font-mono text-fg text-xs break-all">{log.facility}</span>
          </div>
          <div className="bg-canvas p-2.5 rounded-sm border border-line">
            <span className="text-[10px] uppercase font-semibold text-fg-muted block mb-1">Severity Code</span>
            <span className="font-mono text-fg text-xs break-all">{log.severity}</span>
          </div>
        </div>

        {/* Formatted Message Box */}
        <div>
          <div className="flex flex-wrap items-center justify-between gap-x-2 mb-1.5">
            <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider flex items-center gap-1 whitespace-nowrap">
              <Terminal className="w-3.5 h-3.5 text-fg-muted" />
              <span>Message Payload</span>
            </span>
            <div className="flex items-center gap-1 -mr-1 ml-auto">
              {jsonMessage && (
                <div role="group" aria-label="Show the message as" className="flex items-center gap-1">
                  <Button
                    variant={messageView === 'tree' ? 'secondary' : 'ghost'}
                    size="sm"
                    aria-pressed={messageView === 'tree'}
                    onClick={() => setMessageView('tree')}
                  >
                    Tree
                  </Button>
                  <Button
                    variant={messageView === 'text' ? 'secondary' : 'ghost'}
                    size="sm"
                    aria-pressed={messageView === 'text'}
                    onClick={() => setMessageView('text')}
                  >
                    Text
                  </Button>
                </div>
              )}
              <CopyButton text={cleanedPayload} label="Copy Message" title="Copy message payload" className="whitespace-nowrap" />
            </div>
          </div>
          {showTree && jsonMessage ? (
            <div data-arrow-scroll className="bg-canvas border border-line rounded-lg p-2 max-h-96 overflow-y-auto select-text">
              {jsonMessage.prefix && (
                <div className="font-mono text-xs text-fg-soft whitespace-pre-wrap break-all px-1 pb-1 mb-1 border-b border-line-subtle">
                  {jsonMessage.prefix}
                </div>
              )}
              <JsonTree key={log.id} value={jsonMessage.value} label="Message as JSON" />
            </div>
          ) : (
            // Focusable, so keyboard users can scroll a long message
            <div
              tabIndex={0}
              role="region"
              data-arrow-scroll
              aria-label="Message text"
              className="bg-canvas border border-line rounded-lg p-3 font-mono text-fg text-xs whitespace-pre-wrap break-all select-text max-h-60 overflow-y-auto focus:outline-hidden focus-visible:ring-1 focus-visible:ring-accent-500"
            >
              {/* Sanitized text element without dangerouslySetInnerHTML */}
              {cleanedPayload.trim() ? (
                cleanedPayload
              ) : (
                <span className="italic text-fg-subtle select-none">(empty message)</span>
              )}
            </div>
          )}
        </div>

        {/* Raw Syslog / Container Envelope */}
        <div>
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider">
              {rawLabel}
            </span>
            <CopyButton
              text={log.raw ?? ''}
              label="Copy Raw"
              title="Copy raw log record"
              className="-mr-1"
            />
          </div>
          <div
            tabIndex={0}
            role="region"
            data-arrow-scroll
            aria-label={rawLabel}
            className="bg-canvas border border-line rounded-lg p-3 font-mono text-fg-muted text-[11px] whitespace-pre-wrap break-all select-text max-h-36 overflow-y-auto focus:outline-hidden focus-visible:ring-1 focus-visible:ring-accent-500"
          >
            {stripAnsi(log.raw).trim() ? (
              stripAnsi(log.raw)
            ) : (
              <span className="italic text-fg-subtle select-none">(empty)</span>
            )}
          </div>
        </div>

        {/* Surrounding Context Inspector */}
        <div className="order-2 sm:order-0 pt-2 border-t border-line-subtle">
          <div className="flex items-center justify-between gap-2 mb-2 flex-wrap">
            <Button
              variant="link"
              linkTone="muted"
              underline={false}
              onClick={() => setShowContext(!showContext)}
              icon={<Layers className="w-3.5 h-3.5" />}
            >
              <span>{showContext ? 'Hide Surrounding Context' : 'Load Surrounding Context (±5 Lines)'}</span>
            </Button>

            {showContext && (
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-1.5 text-[11px] text-fg-muted cursor-pointer select-none">
                  <Checkbox
                    checked={sameAppOnly}
                    onChange={(e) => setSameAppOnly(e.target.checked)}
                  />
                  <span>Same App Only ({log.app_name})</span>
                </label>

                {aiEnabled && contextLogs.length > 0 && !isLoadingContext && (
                  <Button
                    variant="primary"
                    size="sm"
                    title="Add Context to AI Analysis"
                    onClick={handleInspectTargetAndContext}
                    icon={<Sparkles className="w-3.5 h-3.5" />}
                  >
                    <span>Inspect Target + Context ({targetAndContextLogs.length} logs)</span>
                  </Button>
                )}
              </div>
            )}
          </div>

          {showContext && (
            <div className="bg-canvas border border-line rounded-lg overflow-hidden">
              {isLoadingContext && contextLogs.length === 0 ? (
                <div className="p-4 text-center text-fg-muted font-mono">Loading surrounding context...</div>
              ) : contextError ? (
                <div role="alert" className="p-4 text-center text-danger-400 font-mono">{contextError}</div>
              ) : contextLogs.length === 0 ? (
                <div className="p-4 text-center text-fg-muted font-mono">No surrounding logs found.</div>
              ) : (
                <div ref={contextListRef} className="font-mono text-[11px] divide-y divide-line-subtle max-h-80 overflow-y-auto">
                  {contextLogsNewestFirst.map((ctxLog) => {
                    const isTarget = ctxLog.id === log.id;
                    const canOpen = !isTarget && Boolean(onInspectLog);
                    return (
                      // A row opens its log on a click anywhere in it (not one that ends a text selection); its #id is
                      // the button for the keyboard, so the message stays selectable
                      <div
                        key={ctxLog.id}
                        data-log-id={ctxLog.id}
                        tabIndex={isTarget ? -1 : undefined}
                        onClick={canOpen ? handleContextRowClick(ctxLog) : undefined}
                        className={`p-2 flex items-start gap-2 border-l-2 focus:outline-hidden focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent-500 ${
                          isTarget
                            ? 'bg-accent-950/40 border-l-accent-500'
                            : `border-l-transparent hover:bg-surface/50${canOpen ? ' cursor-pointer' : ''}`
                        }`}
                      >
                        {canOpen ? (
                          <RowButton
                            onClick={() => inspectLog(ctxLog, true)}
                            aria-label={`Open log #${ctxLog.id}`}
                            className="w-auto! shrink-0 text-fg-muted select-none"
                          >
                            #{ctxLog.id}
                          </RowButton>
                        ) : (
                          <span className="text-fg-muted shrink-0 select-none">#{ctxLog.id}</span>
                        )}
                        <span className="text-fg-muted shrink-0 select-none">
                          {formatLocalTimestamp(ctxLog.timestamp, true, effectiveTimezone).slice(11, 19)}
                        </span>
                        <SeverityBadge severity={ctxLog.severity} className="shrink-0" />
                        {/* With "Same App Only" every row shares the app, so the column is left out */}
                        {!sameAppOnly && (
                          <span title={ctxLog.app_name}
                            data-testid="context-app-name"
                            className="text-fg-muted shrink-0 w-24 truncate"
                          >
                            {ctxLog.app_name}
                          </span>
                        )}
                        <span className={`break-all ${isTarget ? 'text-fg-strong font-semibold' : 'text-fg-soft'}`}>
                          {stripAnsi(ctxLog.message)}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </SlideOver>
  );
};

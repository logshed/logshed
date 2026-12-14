import type { LogEntry } from '../types.ts';
import { dropRuleMessage } from './formatters.ts';
import { dropPatternFromSelection } from './selectionPattern.ts';

/** The fields a new severity rule starts from (the rest keep the dialog's defaults). */
export interface SeverityRulePrefill {
  sources: string[];
  apps: string[];
  messagePattern: string;
  isRegex: boolean;
  sentSeverity: number | null;
}

/**
 * The new severity rule the log drawer starts from: the log's host (its name, or its address when it
 * has none) and app, its message as the drop rule takes it (plain text, or an escaped regular
 * expression when it holds * or ?, which plain text reads as wildcards), and "Only when sent as" set
 * to the severity the line was sent with. The new severity is left for the user to choose.
 */
export function severityRulePrefillFromLog(log: LogEntry): SeverityRulePrefill {
  const host = (log.source_alias || log.source_ip || '').trim();
  const app = log.app_name?.trim() || '';
  const message = dropPatternFromSelection(dropRuleMessage(log.message), false);
  return {
    sources: host ? [host] : [],
    apps: app ? [app] : [],
    messagePattern: message.pattern,
    isRegex: message.isRegex,
    sentSeverity: log.sent_severity ?? log.severity,
  };
}

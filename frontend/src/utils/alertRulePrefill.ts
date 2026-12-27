import type { AlertRulePrefill } from '../components/alerts/AlertRuleModal.tsx';
import type { LogEntry } from '../types.ts';
import { stripAnsi } from './formatters.ts';

const WARNING = 4;

/**
 * The new alert rule the log drawer's Create Alert Rule starts from: named after the log's app (or
 * its host), filtered to its host (its name, or its address when it has none) and to its app when
 * that is a known app, with the whole stored message to select a pattern from. A log at Warning or
 * worse also sets the severity filter: without it the rule fires on the app's routine lines, and
 * its cooldown then hides the next real problem.
 */
export function alertRulePrefillFromLog(log: LogEntry, knownApps: string[]): AlertRulePrefill {
  const appName = log.app_name?.trim() || '';
  const hostName = (log.source_alias || log.source_ip || '').trim();
  return {
    name: appName ? `Alert on ${appName}` : hostName ? `Alert on ${hostName}` : '',
    filterApps: appName && knownApps.includes(appName) ? [appName] : [],
    filterHosts: hostName ? [hostName] : [],
    filterSeverity: log.severity <= WARNING ? log.severity : undefined,
    referenceMessage: stripAnsi(log.message),
  };
}

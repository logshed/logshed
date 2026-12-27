// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { alertRulePrefillFromLog } from '../utils/alertRulePrefill.ts';
import { LogEntry } from '../types.ts';

const log: LogEntry = {
  id: 1,
  timestamp: '2026-11-15T10:00:00Z',
  received_at: '2026-11-15T10:00:00Z',
  source_ip: '192.168.1.9',
  source_alias: 'nas',
  app_name: 'nginx',
  facility: 1,
  severity: 3,
  message: '\u001b[31mNginx upstream connection timeout\u001b[0m',
  raw: '',
};

describe('alertRulePrefillFromLog', () => {
  it('names the rule after the app and filters to the host and the known app', () => {
    expect(alertRulePrefillFromLog(log, ['nginx', 'sshd'])).toEqual({
      name: 'Alert on nginx',
      filterApps: ['nginx'],
      filterHosts: ['nas'],
      filterSeverity: 3,
      referenceMessage: 'Nginx upstream connection timeout',
    });
  });

  it('keeps a leading level, so the reference text is the stored message that patterns match', () => {
    const prefill = alertRulePrefillFromLog({ ...log, message: 'ERROR: Backup of VM 105 failed' }, ['nginx']);
    expect(prefill.referenceMessage).toBe('ERROR: Backup of VM 105 failed');
  });

  it('starts at the severity of a log at Warning or worse, and at any severity for routine logs', () => {
    const severityFor = (severity: number) => alertRulePrefillFromLog({ ...log, severity }, []).filterSeverity;
    expect([0, 2, 3, 4].map(severityFor)).toEqual([0, 2, 3, 4]);
    expect([5, 6, 7].map(severityFor)).toEqual([undefined, undefined, undefined]);
  });

  it('leaves the app filter empty when the app is not among the known apps', () => {
    expect(alertRulePrefillFromLog({ ...log, app_name: 'mystery-app' }, ['nginx']).filterApps).toEqual([]);
  });

  it('names the rule after the host when the log has no app, and uses the address when the host has no name', () => {
    const prefill = alertRulePrefillFromLog({ ...log, app_name: '', source_alias: '' }, []);
    expect(prefill.name).toBe('Alert on 192.168.1.9');
    expect(prefill.filterHosts).toEqual(['192.168.1.9']);
  });
});

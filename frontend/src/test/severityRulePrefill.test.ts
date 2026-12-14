// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { severityRulePrefillFromLog } from '../utils/severityRulePrefill.ts';
import type { LogEntry } from '../types.ts';

const log: LogEntry = {
  id: 1, timestamp: '2026-12-01T00:00:00Z', received_at: '2026-12-01T00:00:00Z', source_ip: '192.168.1.5',
  source_alias: 'nas', app_name: 'apcupsd', facility: 1, severity: 3, message: 'UPS Self Test completed', raw: '',
};

describe('severityRulePrefillFromLog', () => {
  it('takes the host, app, message and the severity the line was sent with', () => {
    expect(severityRulePrefillFromLog({ ...log, severity: 6, sent_severity: 3 })).toEqual({
      sources: ['nas'], apps: ['apcupsd'], messagePattern: 'UPS Self Test completed', isRegex: false, sentSeverity: 3,
    });
    expect(severityRulePrefillFromLog(log).sentSeverity).toBe(3);
  });

  it('uses the address for a host with no name, and leaves an empty app out', () => {
    const prefill = severityRulePrefillFromLog({ ...log, source_alias: '', app_name: '' });
    expect(prefill.sources).toEqual(['192.168.1.5']);
    expect(prefill.apps).toEqual([]);
  });

  it('escapes a message holding * or ?, which plain text would read as wildcards', () => {
    const prefill = severityRulePrefillFromLog({ ...log, message: 'disk 1 at 99%? check *now*' });
    expect(prefill).toMatchObject({ messagePattern: 'disk 1 at 99%\\? check \\*now\\*', isRegex: true });
  });
});

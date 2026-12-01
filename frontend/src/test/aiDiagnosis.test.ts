// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { splitStreamedDiagnosis } from '../utils/aiDiagnosis.ts';

const FULL = '## Summary\nDNS refused.\n\n## Root Cause Analysis\nUpstream down.\n\n## Actionable Remediation\n1. Restart dnsmasq.';

describe('splitStreamedDiagnosis', () => {
  it('splits a whole answer as the server does', () => {
    expect(splitStreamedDiagnosis(FULL)).toEqual({
      summary: 'DNS refused.',
      root_cause: 'Upstream down.',
      remediation: '1. Restart dnsmasq.',
      hasSummary: true,
      hasRootCause: true,
      hasRemediation: true,
    });
  });

  it('starts each card when its heading arrives, in order', () => {
    const seen: string[][] = [];
    for (let end = 1; end <= FULL.length; end++) {
      const parts = splitStreamedDiagnosis(FULL.slice(0, end));
      const cards = [parts.hasSummary && 'summary', parts.hasRootCause && 'root_cause', parts.hasRemediation && 'remediation']
        .filter((c): c is string => Boolean(c));
      if (seen.at(-1)?.join() !== cards.join()) seen.push(cards);
    }
    expect(seen).toEqual([[], ['summary'], ['summary', 'root_cause'], ['summary', 'root_cause', 'remediation']]);
  });

  it('never shows a heading half written in the card before it', () => {
    for (let end = 1; end <= FULL.length; end++) {
      const { summary, root_cause } = splitStreamedDiagnosis(FULL.slice(0, end));
      expect(summary).not.toContain('#');
      expect(root_cause).not.toContain('#');
    }
    expect(splitStreamedDiagnosis('## Summary\nDNS refused.\n\n## Root Ca').summary).toBe('DNS refused.');
    expect(splitStreamedDiagnosis('## Summary\nDNS refused.\n\n## Root Ca').hasRootCause).toBe(false);
  });

  it('puts text before any heading, or an answer without headings, in Summary', () => {
    expect(splitStreamedDiagnosis('The upstream server')).toMatchObject({ summary: 'The upstream server', hasSummary: true, hasRootCause: false });
    expect(splitStreamedDiagnosis('Here is my analysis.\n\n## Summary\nDNS')).toMatchObject({ summary: 'DNS', hasSummary: true });
    expect(splitStreamedDiagnosis('')).toMatchObject({ summary: '', hasSummary: false });
  });

  it('matches the headings without regard to case, with or without "Analysis"', () => {
    const parts = splitStreamedDiagnosis('## summary\nA\n## root cause\nB\n## actionable remediation\nC');
    expect([parts.summary, parts.root_cause, parts.remediation]).toEqual(['A', 'B', 'C']);
  });

  it('keeps a code block that is still open in its card', () => {
    const parts = splitStreamedDiagnosis('## Summary\nS\n## Actionable Remediation\n```bash\ndocker restart dns');
    expect(parts.remediation).toBe('```bash\ndocker restart dns');
  });

  it('holds back a last line starting with #, even one that is not a section heading', () => {
    expect(splitStreamedDiagnosis('## Summary\nS\n### Det').summary).toBe('S');
    expect(splitStreamedDiagnosis('## Summary\nS\n### Details\nMore').summary).toBe('S\n### Details\nMore');
  });
});

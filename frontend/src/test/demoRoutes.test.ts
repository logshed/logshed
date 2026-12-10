// @vitest-environment node
// The browser demo (src/demo) must answer every /api path the web UI calls, or a page breaks in the demo
// without anyone noticing. This reads the paths from src/api/*.ts and asks the demo's router about each.
import { describe, it, expect, vi, beforeAll, afterAll } from 'vitest';
import fs from 'fs';
import path from 'path';
import { splitStreamedDiagnosis } from '../utils/aiDiagnosis.ts';

const apiDir = path.resolve(__dirname, '../api');

// Paths built in a variable, with the method the call uses
const EXTRA: Array<[string, string]> = [
  ['POST', '/api/ai/audit/1/follow-up'],
  ['POST', '/api/ai/audit/1/follow-up/stream'],
  ['POST', '/api/ai/diagnose/stream'],
];

function calledPaths(): Array<[string, string]> {
  const found: Array<[string, string]> = [];
  for (const file of fs.readdirSync(apiDir).filter((f) => f.endsWith('.ts'))) {
    const text = fs.readFileSync(path.join(apiDir, file), 'utf8');
    const lines = text.split('\n');
    for (const m of text.matchAll(/(apiFetch\w*|postStream)\s*(?:<[^(]*>)?\(\s*(['`])(\/api\/[^'`]*)\2(\s*\+)?/g)) {
      // `/${id}` is a path segment; any other `${...}` starts a query string
      let p = m[3].replace(/\/\$\{[^}]*\}/g, '/1').replace(/\$\{.*$/, '').split('?')[0];
      if (m[4] || p.endsWith('/')) p = p.replace(/\/?$/, '/1');
      // A path built after the literal (`... + '/install'`)
      const tail = text.slice((m.index ?? 0) + m[0].length).match(/^\s*[\w.]+(?:\([^)]*\))?\s*\+\s*'([^']*)'/);
      if (tail) p += tail[1];
      // The call's options, up to the end of the function
      const startLine = text.slice(0, m.index ?? 0).split('\n').length - 1;
      const end = lines.findIndex((l, j) => j > startLine && /^}/.test(l));
      const call = lines.slice(startLine, end < 0 ? undefined : end).join('\n');
      const method = call.match(/method:\s*'(\w+)'/)?.[1] ?? (m[1] === 'postStream' ? 'POST' : 'GET');
      found.push([method, p]);
    }
  }
  return [...found, ...EXTRA];
}

describe('browser demo routes', () => {
  let hasRoute: (method: string, path: string) => boolean;
  let escapeRegExp: (text: string) => string;
  let handle: (method: string, url: URL, body: null) => unknown;
  let streamDiagnosis: typeof import('../demo/server.ts').streamDiagnosis;
  let streamFollowUp: typeof import('../demo/server.ts').streamFollowUp;
  beforeAll(async () => {
    vi.useFakeTimers();
    ({ hasRoute, escapeRegExp, handle, streamDiagnosis, streamFollowUp } = await import('../demo/server.ts'));
  });
  afterAll(() => {
    vi.useRealTimers();
  });

  it('streams its diagnosis in chunks that the dialog splits into the finished result', async () => {
    const text = streamDiagnosis({ log_ids: [] }).text();
    // The demo's log trickle never stops, so run a minute of timers rather than all of them
    await vi.advanceTimersByTimeAsync(60_000);
    const events = (await text).split('\n\n').filter(Boolean).map((frame) => JSON.parse(frame.replace(/^data: /, '')));
    const stages = events.map((e) => e.stage);
    expect(stages.slice(0, 2)).toEqual(['init', 'calling']);
    expect(stages.at(-1)).toBe('complete');
    const deltas = events.filter((e) => e.stage === 'delta');
    expect(deltas.length).toBeGreaterThan(20);
    const { summary, root_cause, remediation } = splitStreamedDiagnosis(deltas.map((e) => e.content).join(''));
    const result = events.at(-1).result;
    expect({ summary, root_cause, remediation }).toEqual({
      summary: result.summary, root_cause: result.root_cause, remediation: result.remediation,
    });
  });

  it('starts a follow-up thread empty, as a real server does, and clears it to empty', async () => {
    const text = streamDiagnosis({ log_ids: [] }).text();
    await vi.advanceTimersByTimeAsync(60_000);
    const auditId = JSON.parse((await text).trim().split('\n\n').at(-1)!.replace(/^data: /, '')).result.audit_id;
    const thread = () => handle('GET', new URL(`https://demo.test/api/ai/audit/${auditId}/messages`), null) as { messages: unknown[]; turn_count: number };
    expect(thread()).toMatchObject({ messages: [], turn_count: 0 });

    const reply = streamFollowUp(auditId, { message: 'Why?' }).text();
    await vi.advanceTimersByTimeAsync(60_000);
    await reply;
    expect(thread()).toMatchObject({ turn_count: 1 });
    expect(thread().messages.map((m) => (m as { role: string }).role)).toEqual(['user', 'assistant']);

    handle('DELETE', new URL(`https://demo.test/api/ai/audit/${auditId}/messages`), null);
    expect(thread()).toMatchObject({ messages: [], turn_count: 0 });
  });

  it('reads a believable number of paths from src/api', () => {
    expect(calledPaths().length).toBeGreaterThan(60);
  });

  it('answers every method and path the web UI calls', () => {
    const missing = calledPaths().filter(([m, p]) => !hasRoute(m, p)).map(([m, p]) => `${m} ${p}`);
    expect(missing).toEqual([]);
  });

  it('shows the retention a new install has, not a raised MAX_RETENTION_DAYS', () => {
    const settings = handle('GET', new URL('https://demo.test/api/settings'), null) as Record<string, unknown>;
    expect(settings.retention_days).toBe(14);
    expect(settings.max_retention_days).toBe(30);
    expect(settings.retention_overridden ?? false).toBe(false);
  });

  it('puts the cleanup preview cutoff at the retention asked about', () => {
    const preview = handle('GET', new URL('https://demo.test/api/maintenance/prune/preview?retention_days=7'), null) as { cutoff: string };
    const daysBack = (Date.now() - new Date(preview.cutoff).getTime()) / 86400_000;
    expect(daysBack).toBeCloseTo(7, 3);
  });

  it('gives a pattern the same id in a filtered list as in its detail', () => {
    type Pat = { id: number; app_name: string; template: string };
    const all = (handle('GET', new URL('https://demo.test/api/patterns?limit=500'), null) as { patterns: Pat[] }).patterns;
    const app = all.at(-1)!.app_name;
    const filtered = (handle('GET', new URL(`https://demo.test/api/patterns?app_name=${encodeURIComponent(app)}&limit=500`), null) as { patterns: Pat[] }).patterns;
    expect(filtered.length).toBeGreaterThan(0);
    for (const pat of filtered) {
      const detail = handle('GET', new URL(`https://demo.test/api/patterns/${pat.id}`), null) as Pat;
      expect([detail.app_name, detail.template]).toEqual([pat.app_name, pat.template]);
    }
  });

  it('matches a route base literally, whatever characters it holds', () => {
    const base = '/api/a.b+c(d)[e]{f}|g*h?i^j$k\\l';
    const route = new RegExp(`^${escapeRegExp(base)}$`);
    expect(route.test(base)).toBe(true);
    expect(route.test('/api/aXb+c(d)[e]{f}|g*h?i^j$k\\l')).toBe(false);
    expect(new RegExp(`^${escapeRegExp('/api/a.b')}$`).test('/api/axb')).toBe(false);
  });
});

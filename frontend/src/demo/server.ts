// The fake backend: answers the app's /api requests from in-memory data, in the browser.
import { sortNames } from '../utils/sortNames.ts';
import type {
  LogEntry, LogFacetsResponse, AiDiagnosisRequest, AiDiagnosisResponse, AiConversationMessage,
  AiDiagnosisStreamEvent, AiFollowUpStreamEvent, AlertRule, MaintenanceSchedule, SystemSettings,
} from '../types.ts';
import type * as G from '../api/generated.ts';
import { NO_APP_NAME } from '../utils/filters.ts';
import { matchesSearchQuery } from '../utils/searchQuery.ts';
import { makeHistory, makeLog } from './generator.ts';
import * as store from './store.ts';
import { FOLLOW_UPS, pickDiagnosis } from './aiAnswers.ts';

export const DEMO_VERSION = '1.5.1';
const MAX_LOGS = 20000;

const logs: LogEntry[] = makeHistory();
const listeners = new Set<(log: LogEntry) => void>();

/** A wildcard pattern (* and ?) as regular expression source, every other character literal. */
function globSource(pattern: string): string {
  return pattern.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.');
}

/** A host or app pattern list as rules read it: comma-separated, * and ? wildcards, any letter case; empty matches all. */
function patternListMatches(list: unknown, ...values: (string | null | undefined)[]): boolean {
  const patterns = String(list || '').split(',').map((p) => p.trim().toLowerCase()).filter(Boolean);
  if (!patterns.length) return true;
  return patterns.some((p) => {
    const re = new RegExp(`^${globSource(p)}$`);
    return values.some((v) => v && re.test(v.trim().toLowerCase()));
  });
}

/** "Check last 24h" over the demo's logs (they are few, so every one is checked). */
function previewRule(matches: (log: LogEntry) => boolean) {
  const since = Date.now() - 24 * 3600_000;
  const recent = logs.filter((l) => Date.parse(l.timestamp) >= since).sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp));
  const hits = recent.filter(matches);
  return {
    matched: hits.length, checked: recent.length, complete: true, stopped_by: null, row_cap: 200000,
    window_start: new Date(since).toISOString(), oldest_checked: recent.at(-1)?.timestamp ?? null,
    pattern_timeouts: 0, examples: hits.slice(0, 5), error: null,
  };
}

/** A message matcher for a rule pattern, or the reason the pattern cannot be read. */
function messageMatcher(pattern: string, isRegex: boolean, wildcards: boolean): ((msg: string) => boolean) | string {
  const p = pattern.trim();
  if (!p || p === '*') return () => true;
  if (isRegex) {
    try {
      const re = new RegExp(p, 'i');
      return (msg) => re.test(msg);
    } catch (e) {
      return String((e as Error).message);
    }
  }
  if (wildcards && /[*?]/.test(p)) {
    const re = new RegExp(globSource(p.toLowerCase()));
    return (msg) => re.test(msg.toLowerCase());
  }
  return (msg) => msg.toLowerCase().includes(p.toLowerCase());
}
const conversations = new Map<number, AiConversationMessage[]>();
let nextAuditId = 1;
let nextMessageId = 1;
let settings: SystemSettings = {
  ai_enabled: true,
  ai_provider: 'gemini',
  ai_model: 'gemini-flash-latest',
  has_ai_api_key: true,
  ai_api_key: '********',
  ai_base_url: null,
  ai_system_prompt: '',
  ai_providers_config: {},
  // A new install's: 14 days, and a slider up to 30 (no MAX_RETENTION_DAYS)
  retention_days: 14,
  max_retention_days: 30,
  retention_overridden: false,
  backup_before_migration: true,
  backup_before_migration_overridden: false,
  internal_log_level: 'INFO',
  check_for_updates: false,
  show_severity_rewrite_markers: true,
  maintenance_until: null,
  ai_timeout: 60,
  app_url: 'https://demo.logshed.dev',
  allow_private_notification_targets: true,
  trusted_proxies: '',
  trust_docker_proxies: false,
  cookie_secure: false,
  syslog_max_tcp_connections: 250,
  syslog_tcp_inactivity_timeout: 0,
  enable_mcp: false,
  daily_digest_enabled: false,
  daily_digest_channel_id: null,
  daily_digest_schedule_time: '09:00',
  daily_digest_last_run: null,
  server_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  server_tz_name: Intl.DateTimeFormat().resolvedOptions().timeZone,
  server_tz_offset_minutes: -new Date().getTimezoneOffset(),
  syslog_port: 1514,
  syslog_tls_port: null,
  oidc: {
    oidc_enabled: null, issuer_url: '', client_id: '', client_secret: '', scopes: '', provider_name: '', allowed_groups: '', groups_claim: '',
    disable_password_login: null, auto_redirect: null,
    env: {
      issuer_url: '', client_id: '', client_secret_set: false, scopes: '', provider_name: '', allowed_groups: '', groups_claim: '',
      disable_password_login: null, auto_redirect: null, ca_cert_file: '',
    },
    redirect_uri: 'https://logshed.example.com/api/auth/oidc/callback', enabled: false, problem: null, password_login: 'on',
    auto_redirect_active: false, password_switch_overridden: false, auto_redirect_overridden: false,
  },
};

/** Add one new log line every 0.3 to 1.2 seconds and hand it to the open live streams. */
function trickle() {
  const log = makeLog(new Date());
  logs.push(log);
  if (logs.length > MAX_LOGS) logs.splice(0, logs.length - MAX_LOGS);
  listeners.forEach((fn) => fn(log));
  checkAlerts(log);
  setTimeout(trickle, 300 + Math.random() * 900);
}
setTimeout(trickle, 1000);

export function subscribe(fn: (log: LogEntry) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

const list = (v: string | null) => (v ? v.split(',').map((s) => s.trim()).filter(Boolean) : []);
// App names as the server reads them: NO_APP_NAME is a log stored without one
const appList = (v: string | null) => list(v).map((name) => (name === NO_APP_NAME ? '' : name));

export function logFilter(params: URLSearchParams): (log: LogEntry) => boolean {
  const sevMax = params.get('severity_max');
  const sources = list(params.get('source'));
  const apps = appList(params.get('app_name'));
  const notSources = list(params.get('exclude_source'));
  const notApps = appList(params.get('exclude_app'));
  const from = params.get('from') ? Date.parse(params.get('from')!) : null;
  const to = params.get('to') ? Date.parse(params.get('to')!) : null;
  const query = params.get('query') || undefined;
  return (log) => {
    if (sevMax !== null && log.severity > Number(sevMax)) return false;
    if (sources.length && !sources.includes(log.source_alias) && !sources.includes(log.source_ip)) return false;
    if (apps.length && !apps.includes(log.app_name ?? '')) return false;
    if (notSources.includes(log.source_alias) || notSources.includes(log.source_ip)) return false;
    if (notApps.includes(log.app_name ?? '')) return false;
    const t = Date.parse(log.timestamp);
    if (from !== null && t < from) return false;
    if (to !== null && t > to) return false;
    return !query || matchesSearchQuery(log, query);
  };
}

// The histogram's bucket sizes in seconds, as the server's: about 60 bars, whole hours above 12 hours
const HISTOGRAM_BUCKETS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800];
const RELATIVE_MS: Record<string, number> = { '15m': 900_000, '1h': 3_600_000, '6h': 21_600_000, '24h': 86_400_000, '7d': 604_800_000 };

/** A From or To value as epoch ms: ISO, a relative preset or since_midnight (browser time in the demo). */
function demoTime(value: string | null, now: number): number | null {
  if (!value) return null;
  if (value === 'since_midnight') return new Date(new Date(now).setHours(0, 0, 0, 0)).getTime();
  if (RELATIVE_MS[value]) return now - RELATIVE_MS[value];
  const parsed = Date.parse(value);
  return isNaN(parsed) ? null : parsed;
}

/** The volume histogram over the demo's logs, bucketed as the server does (on UTC, not the server clock). */
export function demoHistogram(q: URLSearchParams, now: number = Date.now()) {
  const to = demoTime(q.get('to'), now) ?? now;
  const from = demoTime(q.get('from'), now) ?? to - 3_600_000;
  const span = Math.max(to - from, 1000) / 1000;
  // A pattern's chart: its logs only, in bars of 15 minutes or more, as the miner counts them
  const patternId = q.get('pattern_id') ? Number(q.get('pattern_id')) : null;
  const minSize = patternId ? 900 : 1;
  const size = HISTOGRAM_BUCKETS.find((s) => s >= minSize && !(s < 3600 && span > 43200) && span / s <= 60) ?? 604800;
  const sizeMs = size * 1000;
  const first = Math.floor(from / sizeMs) * sizeMs;
  const params = new URLSearchParams(q);
  params.set('from', new Date(from).toISOString());
  params.set('to', new Date(to).toISOString());
  const match = logFilter(params);
  const buckets = [];
  for (let start = first; start < to; start += sizeMs) {
    buckets.push({ start: Math.max(start, from), end: Math.min(start + sizeMs, to), error: 0, warning: 0, info: 0, debug: 0 });
  }
  for (const log of logs) {
    if (!match(log)) continue;
    if (patternId && demoPatternId(`${log.app_name}\0${demoTemplateFor(log.message)}`) !== patternId) continue;
    const b = buckets[Math.floor((Date.parse(log.timestamp) - first) / sizeMs)];
    if (!b) continue;
    const s = log.severity;
    if (s <= 3) b.error++;
    else if (s === 4) b.warning++;
    else if (s <= 6) b.info++;
    else b.debug++;
  }
  const iso = (ms: number) => new Date(ms).toISOString();
  return {
    range_from: iso(from),
    range_to: iso(to),
    bucket_seconds: size,
    buckets: buckets.map((b) => ({ ...b, start: iso(b.start), end: iso(b.end) })),
    // The demo's patterns are worked out from every log, so all of them are counted
    min_bucket_seconds: patternId ? minSize : null,
    counted_from: null,
    counted_to: patternId ? iso(now) : null,
    uncounted_days: patternId ? [] : null,
  };
}

export class DemoHttpError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

const notInDemo = (what: string) => new DemoHttpError(403, `${what} is not available in the demo. Install LogShed to try it on your own logs.`);

type Body = Record<string, any> | null;
type Handler = (m: RegExpMatchArray, q: URLSearchParams, body: Body) => unknown;

function facets(): LogFacetsResponse {
  const hostToApps: Record<string, Set<string>> = {};
  const appToHosts: Record<string, Set<string>> = {};
  for (const l of logs) {
    (hostToApps[l.source_alias] ??= new Set()).add(l.app_name);
    (appToHosts[l.app_name] ??= new Set()).add(l.source_alias);
  }
  const asLists = (r: Record<string, Set<string>>) => Object.fromEntries(Object.entries(r).map(([k, v]) => [k, sortNames(v)]));
  return {
    sources: sortNames(Object.keys(hostToApps)),
    apps: sortNames(Object.keys(appToHosts)),
    host_to_apps: asLists(hostToApps),
    app_to_hosts: asLists(appToHosts),
    source_app_mapping: asLists(hostToApps),
    truncated: false,
    limit: 500,
    former_docker_aliases: [],
    self_reported_sources: {},
  };
}

function logContext(id: number, q: URLSearchParams) {
  const lines = Number(q.get('lines') || 10);
  const idx = logs.findIndex((l) => l.id === id);
  if (idx < 0) throw new DemoHttpError(404, 'Log not found');
  const target = logs[idx];
  const sameApp = q.get('same_app') === 'true';
  const pool = logs.filter((l) => l.source_alias === target.source_alias && (!sameApp || l.app_name === target.app_name));
  const at = pool.indexOf(target);
  return { target_id: id, logs: pool.slice(Math.max(0, at - lines), at + lines + 1) };
}

function selectedLogs(ids: number[]): LogEntry[] {
  const set = new Set(ids);
  return logs.filter((l) => set.has(l.id));
}

// A thread holds only the follow-up questions and replies, as on a real server: the diagnosis is shown above it
function startConversation(result: Omit<AiDiagnosisResponse, 'audit_id'>, req: AiDiagnosisRequest): AiDiagnosisResponse {
  const auditId = nextAuditId++;
  conversations.set(auditId, []);
  void req;
  return { ...result, audit_id: auditId };
}

function diagnose(body: Body): AiDiagnosisResponse {
  const req = (body || {}) as AiDiagnosisRequest;
  const chosen = selectedLogs(req.log_ids || []);
  return startConversation({ ...pickDiagnosis(chosen), model_used: String(settings.ai_model) }, req);
}

const nowIso = () => new Date().toISOString();

/** A model in the demo's model list: no description, prices or thinking. */
const demoModel = (id: string, name: string): G.AiModelInfo => ({
  id, name, description: null, is_deprecated: false,
});
function found<T>(item: T | undefined): T {
  if (item === undefined) throw new DemoHttpError(404, 'Not found');
  return item;
}

/** `text` with every RegExp special character escaped, so a pattern built from it matches it literally. */
export function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
}

/** An ISO time the given number of seconds ago. */
function secondsAgo(seconds: number): string {
  return new Date(Date.now() - seconds * 1000).toISOString();
}

/** List, create, update and delete routes for one collection. */
function crud<T extends { id: number }>(base: string, coll: store.Collection<T>, make: (body: Record<string, any>) => Omit<T, 'id'>): Array<[string, RegExp, Handler]> {
  const esc = escapeRegExp(base);
  const one = new RegExp(`^${esc}\\/(\\d+)$`);
  return [
    ['GET', new RegExp(`^${esc}$`), () => coll.items],
    ['POST', new RegExp(`^${esc}$`), (_m, _q, b) => coll.add(make(b || {}))],
    ['GET', one, (m) => found(coll.get(Number(m[1])))],
    ['PUT', one, (m, _q, b) => found(coll.update(Number(m[1]), { ...(b || {}), updated_at: nowIso() } as unknown as Partial<T>))],
    ['DELETE', one, (m) => { coll.remove(Number(m[1])); return { status: 'ok' }; }],
  ];
}

function importRules(body: Body, add: (rule: any) => unknown) {
  const rules = (Array.isArray(body) ? body : (body?.rules as unknown[])) || [];
  rules.forEach((r) => { const { id: _id, ...rest } = r as Record<string, unknown>; add(rest); });
  return { imported: rules.length, skipped: 0, errors: [] };
}

function maintenanceState() {
  const now = Date.now();
  const live = store.sessions.filter((x) => Date.parse(x.expires_at) > now);
  store.sessions.splice(0, store.sessions.length, ...live);
  const until = live.length ? live.map((x) => x.expires_at).sort().slice(-1)[0] : null;
  return {
    active: live.length > 0, until, on_demand_until: until, reason: live[0]?.reason ?? null, schedule_name: null,
    schedules: store.schedules, server_time: new Date().toISOString(),
    server_timezone: String(settings.server_timezone), remaining_seconds: until ? Math.round((Date.parse(until) - now) / 1000) : 0,
    active_sessions_count: live.length, sessions: live,
    log_handling: 'silence_alerts',
    silences_all_alerts: live.some((x) => !x.target_app && !x.target_host),
  };
}

/** Whether a running session with a target covers this log (the demo compares names exactly). */
function inTargetedMaintenance(log: LogEntry): boolean {
  const same = (a: string | null | undefined, b: string) => a?.toLowerCase() === b.toLowerCase();
  return maintenanceState().sessions.some((x) =>
    (x.target_app || x.target_host) &&
    (!x.target_app || same(x.target_app, log.app_name)) &&
    (!x.target_host || same(x.target_host, log.source_alias) || same(x.target_host, log.source_ip))
  );
}

/** Fire the alert rules a new line matches, as the real alert engine would, with each rule's cooldown. */
function checkAlerts(log: LogEntry) {
  if (maintenanceState().silences_all_alerts || inTargetedMaintenance(log)) return;
  for (const rule of store.alertRules.items) {
    if (!rule.is_enabled || !store.matchesRule(rule, log)) continue;
    if (rule.last_triggered_at && Date.parse(log.timestamp) - Date.parse(rule.last_triggered_at) < rule.cooldown_seconds * 1000) continue;
    rule.trigger_count += 1;
    rule.last_triggered_at = log.timestamp;
    const item = store.history.add(store.historyItem({
      rule_id: rule.id, rule_name: rule.name, channel_id: rule.channel_id, trigger_count: 1, sample_log: log.message,
      sample_log_id: log.id, ai_enrichment: false, triggered_at: log.timestamp, source_alias: log.source_alias, app_name: log.app_name,
    }));
    // Newest first
    store.history.items.pop();
    store.history.items.unshift(item);
  }
}

store.seedHistory(logs, () => {
  const auditId = nextAuditId++;
  conversations.set(auditId, []);
  return auditId;
});
const storage = store.storageHistory(logs.length * 40);

function demoTemplateFor(message: string): string {
  const first = (message || '').split('\n')[0].slice(0, 200);
  return first
    .split(/\s+/)
    .filter(Boolean)
    .map((t) => (/\d|^[a-z]+:\/\/|\/[^/\s]+\//i.test(t) ? '<*>' : t))
    .join(' ');
}

/** A pattern's id from its app and template, so it is the same whatever filters the list was read with. */
function demoPatternId(key: string): number {
  let hash = 0;
  for (let i = 0; i < key.length; i++) hash = (Math.imul(hash, 31) + key.charCodeAt(i)) | 0;
  return (hash >>> 0) % 2_000_000_000 + 1;
}

function demoPatterns(q: URLSearchParams): G.PatternListResponse {
  const match = logFilter(q);
  const limit = Number(q.get('limit') || 100);
  const offset = Number(q.get('offset') || 0);
  const sort = q.get('sort') || 'count';
  const order = q.get('order') || 'desc';
  const map = new Map<string, G.PatternSummary>();
  let totalLogs = 0;
  const nowMs = Date.now();
  const startMs = nowMs - 24 * 3600 * 1000;
  for (const log of logs) {
    if (!match(log)) continue;
    totalLogs++;
    const tpl = demoTemplateFor(log.message);
    const key = `${log.app_name}\0${tpl}`;
    let entry = map.get(key);
    if (!entry) {
      entry = {
        id: demoPatternId(key),
        app_name: log.app_name,
        template: tpl,
        sample_message: log.message.slice(0, 500),
        is_overflow: false,
        count: 0,
        total_count: 0,
        first_seen: log.timestamp,
        last_seen: log.timestamp,
        min_severity: log.severity,
        host_count: 0,
        hosts: [],
        sparkline: Array(24).fill(0),
        rewritten_from: [],
      };
      map.set(key, entry);
    }
    entry.count++;
    entry.total_count++;
    if (log.timestamp < entry.first_seen) entry.first_seen = log.timestamp;
    if (log.timestamp > entry.last_seen) entry.last_seen = log.timestamp;
    if (log.severity < entry.min_severity) entry.min_severity = log.severity;
    const host = log.source_alias || log.source_ip;
    if (host && !entry.hosts.includes(host)) {
      entry.host_count++;
      if (entry.hosts.length < 5) entry.hosts.push(host);
    }
    const ts = Date.parse(log.timestamp);
    if (!Number.isNaN(ts)) {
      const idx = Math.max(0, Math.min(23, Math.floor(((ts - startMs) / (24 * 3600 * 1000)) * 24)));
      entry.sparkline[idx]++;
    }
  }
  const items = [...map.values()];
  items.sort((a, b) => {
    let cmp: number;
    if (sort === 'last_seen') cmp = a.last_seen.localeCompare(b.last_seen);
    else if (sort === 'first_seen') cmp = a.first_seen.localeCompare(b.first_seen);
    else if (sort === 'severity') cmp = a.min_severity - b.min_severity;
    else cmp = a.count - b.count;
    return order === 'asc' ? cmp : -cmp;
  });
  return {
    patterns: items.slice(offset, offset + limit),
    total: items.length,
    total_logs: totalLogs,
    limit,
    offset,
    sparkline_buckets: 24,
    sparkline_start: new Date(startMs).toISOString(),
    sparkline_end: new Date(nowMs).toISOString(),
  };
}

const ROUTES: Array<[string, RegExp, Handler]> = [
  ['GET', /^\/api\/auth\/status$/, () => ({
    setup_required: false,
    authenticated: true,
    password_login_enabled: true,
    oidc: { enabled: false, provider_name: '', auto_redirect: false },
  }) satisfies G.AuthStatusResponse],
  ['POST', /^\/api\/auth\/(login|logout|setup)$/, () => ({ status: 'ok' })],
  ['POST', /^\/api\/auth\/password$/, () => { throw notInDemo('Changing the password'); }],
  ['GET', /^\/api\/health$/, () => ({ status: 'ok', db: 'ok', queue_depth: 0, dropped_logs: 0, udp_receive_errors: 0, ingest_rate: 1.4, loop_lag_ms: 0.4, loop_lag_p95_ms: 1.1, loop_lag_max_ms: 2.3 }) satisfies G.HealthResponse],
  ['GET', /^\/api\/system\/version$/, () => ({ current_version: DEMO_VERSION, latest_version: DEMO_VERSION, update_available: false, check_enabled: false, checked_at: null, repo_deprecated: false }) satisfies G.VersionResponse],
  ['GET', /^\/api\/settings$/, () => settings],
  ['POST', /^\/api\/settings$/, (_m, _q, body) => {
    const patch = (body || {}) as Record<string, any>;
    const oidcPatch: Partial<G.OIDCSettings> = {};
    if ('oidc_enabled' in patch) oidcPatch.oidc_enabled = patch.oidc_enabled;
    for (const k of ['issuer_url', 'client_id', 'scopes', 'provider_name', 'allowed_groups', 'groups_claim', 'disable_password_login', 'auto_redirect'] as const) {
      if (`oidc_${k}` in patch) (oidcPatch as any)[k] = patch[`oidc_${k}`];
    }
    if ('oidc_client_secret' in patch && patch.oidc_client_secret !== '********') {
      oidcPatch.client_secret = patch.oidc_client_secret && String(patch.oidc_client_secret).trim() ? '********' : '';
    }
    settings = {
      ...settings,
      ...patch,
      ai_api_key: '********',
      oidc: { ...settings.oidc, ...oidcPatch },
    };
    return { status: 'ok' };
  }],
  ['POST', /^\/api\/settings\/oidc\/test$/, () => ({ ok: false, message: 'The demo does not contact identity providers.' }) satisfies G.OIDCTestResponse],
  ['GET', /^\/api\/patterns$/, (_m, q) => demoPatterns(q)],
  ['GET', /^\/api\/patterns\/(\d+)$/, (m) => {
    const id = Number(m[1]);
    const list = demoPatterns(new URLSearchParams({ limit: '100000' })).patterns;
    const p = found(list.find((item) => item.id === id));
    return {
      id: p.id,
      app_name: p.app_name,
      template: p.template,
      sample_message: p.sample_message,
      is_overflow: p.is_overflow,
      first_seen: p.first_seen,
      last_seen: p.last_seen,
      min_severity: p.min_severity,
      total_count: p.total_count,
      last_24h_count: logs.filter(
        (log) => log.app_name === p.app_name && demoTemplateFor(log.message) === p.template
          && Date.parse(log.timestamp) >= Date.now() - 24 * 3600 * 1000,
      ).length,
    } satisfies G.PatternDetailResponse;
  }],
  ['GET', /^\/api\/logs$/, (_m, q) => {
    const match = logFilter(q);
    const patId = q.get('pattern_id') ? Number(q.get('pattern_id')) : null;
    const pat = patId ? demoPatterns(new URLSearchParams({ limit: '100000' })).patterns.find((p) => p.id === patId) : null;
    const limit = Number(q.get('limit') || 100);
    const offset = Number(q.get('offset') || 0);
    const foundLogs: LogEntry[] = [];
    for (let i = logs.length - 1; i >= 0; i--) {
      const l = logs[i];
      if (!match(l)) continue;
      if (patId && (!pat || l.app_name !== pat.app_name || demoTemplateFor(l.message) !== pat.template)) continue;
      foundLogs.push(l);
    }
    // A pattern-filtered page starts after the before_id cursor, as the server's does
    const beforeId = q.get('before_id');
    const start = patId && beforeId ? foundLogs.findIndex((l) => l.id === Number(beforeId)) + 1 : offset;
    const page = foundLogs.slice(start, start + limit);
    const more = start + limit < foundLogs.length;
    return {
      logs: page,
      total: patId ? page.length + (more ? 1 : 0) : foundLogs.length,
      limit,
      offset,
      total_capped: Boolean(patId) && more,
      query_fallback_reason: null,
      next_before_ts: patId && more ? page[page.length - 1].timestamp : null,
      next_before_id: patId && more ? page[page.length - 1].id : null,
      pattern_scanned: null,
    } satisfies G.LogListResponse;
  }],
  ['GET', /^\/api\/logs\/facets$/, () => facets()],
  ['GET', /^\/api\/logs\/histogram$/, (_m, q) => demoHistogram(q)],
  ['GET', /^\/api\/logs\/(\d+)\/context$/, (m, q) => logContext(Number(m[1]), q)],
  ['DELETE', /^\/api\/logs\/\d+$/, () => { throw notInDemo('Deleting logs'); }],
  ['POST', /^\/api\/logs\/delete(\/preview(\/logs)?)?$/, () => { throw notInDemo('Deleting logs'); }],
  ['POST', /^\/api\/logs\/export$/, () => { throw notInDemo('Downloading logs'); }],
  ['GET', /^\/api\/ai\/models$/, () => ({
    provider: settings.ai_provider, has_api_key: true, is_live: false, cached_at: null, error: null,
    models: [
      demoModel('gemini-flash-latest', 'Gemini Flash (latest)'),
      demoModel('gemini-flash-lite-latest', 'Gemini Flash-Lite (latest)'),
      demoModel('gemini-pro-latest', 'Gemini Pro (latest)'),
    ],
  }) satisfies G.AiModelsResponse],
  ['POST', /^\/api\/ai\/models\/refresh$/, () => { throw notInDemo('Refreshing the model list'); }],
  ['POST', /^\/api\/ai\/preview$/, (_m, _q, body) => {
    const chosen = selectedLogs((body?.log_ids as number[]) || []);
    const lines = chosen.map((l) => `${l.timestamp} ${l.source_alias} ${l.app_name}[${l.severity}]: ${l.message}`).join('\n');
    return {
      redacted_prompt: `Diagnose these log lines from a homelab.\n\n${lines}`,
      estimated_tokens: 180 + lines.length / 4,
      provider: settings.ai_provider, model: settings.ai_model,
      log_count: chosen.length, source_alias: chosen[0]?.source_alias || '', app_name: chosen[0]?.app_name || '',
      system_prompt: 'You are a homelab systems expert. Explain what went wrong, the likely root cause and how to fix it.',
      ai_enabled: true, has_ai_api_key: true,
    } satisfies G.AiPreviewResponse;
  }],
  ['POST', /^\/api\/ai\/diagnose$/, (_m, _q, body) => diagnose(body)],
  ['GET', /^\/api\/ai\/audit\/(\d+)\/messages$/, (m) => {
    const messages = conversations.get(Number(m[1])) || [];
    return { audit_id: Number(m[1]), messages, turn_count: Math.floor(messages.length / 2), max_turns: 10 } satisfies G.AiConversationHistoryResponse;
  }],
  ['POST', /^\/api\/ai\/audit\/(\d+)\/follow-up$/, () => { throw notInDemo('A follow-up without streaming'); }],
  ['DELETE', /^\/api\/ai\/audit\/(\d+)\/messages$/, (m) => { conversations.set(Number(m[1]), []); return { status: 'ok' }; }],
  ...crud('/api/alerts/rules', store.alertRules, (b) => ({
    name: 'New rule', rule_type: 'pattern' as AlertRule['rule_type'], channel_id: null, filter_app: null, filter_host: null, filter_severity: null, match_pattern: null, is_regex: false, threshold_count: 1,
    window_seconds: 60, cooldown_seconds: 300, ai_enrichment: false, is_enabled: true, notify_recovery: true, group_by: null, notify: true, ...b,
    trigger_count: 0, last_triggered_at: null, suppress_until: null, created_at: nowIso(), display_order: store.alertRules.items.length,
  })),
  ['POST', /^\/api\/alerts\/rules\/reset$/, () => {
    store.alertRules.items.forEach((r) => store.alertRules.update(r.id, { trigger_count: 0 }));
    return { status: 'ok' };
  }],
  ['POST', /^\/api\/alerts\/rules\/(\d+)\/reset$/, (m) => found(store.alertRules.update(Number(m[1]), { trigger_count: 0 }))],
  ['PUT', /^\/api\/alerts\/rules\/reorder$/, (_m, _q, b) => store.alertRules.reorder((b?.rule_ids as number[]) || [])],
  ['GET', /^\/api\/alerts\/rules\/export$/, () => ({ rules: store.alertRules.items })],
  ['GET', /^\/api\/alerts\/rules\/(\d+)\/export$/, (m) => ({ rules: [found(store.alertRules.get(Number(m[1])))] })],
  ['POST', /^\/api\/alerts\/rules\/import$/, (_m, _q, b) => importRules(b, (r) => store.alertRules.add({ ...r, trigger_count: 0, last_triggered_at: null, created_at: nowIso() }))],
  ['GET', /^\/api\/alerts\/presets$/, () => store.ALERT_PRESETS],
  ['POST', /^\/api\/alerts\/presets\/([^/]+)\/install$/, (m, _q, b) => {
    const { id: _id, category: _c, description: _d, is_custom: _x, ...p } = found(store.ALERT_PRESETS.find((x) => x.id === decodeURIComponent(m[1])));
    return store.alertRules.add({
      ...p, rule_type: p.rule_type as AlertRule['rule_type'], is_enabled: true,
      notify: b?.notify !== false, channel_id: b?.notify === false ? null : (b?.channel_id as number | null) ?? null,
      trigger_count: 0, last_triggered_at: null, suppress_until: null, created_at: nowIso(), display_order: store.alertRules.items.length,
    });
  }],
  ['POST', /^\/api\/alerts\/test$/, (_m, _q, b) => {
    try {
      return { matched: new RegExp(String(b?.match_pattern || ''), 'i').test(String(b?.sample_log || b?.test_message || '')), extracted_ip: null, error: null } satisfies G.AlertTestResponse;
    } catch (e) {
      return { matched: false, extracted_ip: null, error: String((e as Error).message) } satisfies G.AlertTestResponse;
    }
  }],
  ['POST', /^\/api\/alerts\/preview$/, (_m, _q, b) => {
    const pattern = String(b?.match_pattern || '');
    const isRegex = b?.is_regex ?? /[*+?[\](){}^$|]|\\[dDwWsSbB.]/.test(pattern);
    const message = messageMatcher(pattern, Boolean(isRegex), false);
    if (typeof message === 'string') return { ...previewRule(() => false), checked: 0, error: message };
    const severity = b?.filter_severity as number | null | undefined;
    return previewRule((l) =>
      patternListMatches(b?.filter_app, l.app_name) &&
      patternListMatches(b?.filter_host, l.source_alias, l.source_ip) &&
      (severity === null || severity === undefined || l.severity <= severity) &&
      message(l.message));
  }],
  ['GET', /^\/api\/alerts\/history$/, (_m, q) => {
    const ruleId = q.get('rule_id');
    const items = store.history.items.filter((h) => !ruleId || h.rule_id === Number(ruleId));
    const limit = Number(q.get('limit') || 50);
    const offset = Number(q.get('offset') || 0);
    return { items: items.slice(offset, offset + limit), total: items.length, limit, offset } satisfies G.AlertHistoryListResponse;
  }],
  ['GET', /^\/api\/alerts\/history\/(\d+)$/, (m) => found(store.history.get(Number(m[1])))],
  ['POST', /^\/api\/alerts\/history\/(\d+)\/retry-ai$/, (m, _q, b) => {
    const item = found(store.history.get(Number(m[1])));
    const auditId = nextAuditId++;
    conversations.set(auditId, []);
    item.incident_summary = 'Retried demo analysis: the repeated errors match the alert window.\n\n### Root Cause\nTransient provider timeout cleared on retry.\n\n### Remediation\nVerify the affected service is healthy.';
    item.ai_model = String(b?.model || settings.ai_model);
    item.ai_audit_id = auditId;
    item.tokens_in = 420;
    item.tokens_out = 110;
    item.tokens_used = 530;
    return { item, logs_found: item.trigger_count, logs_expected: item.trigger_count } satisfies G.AlertHistoryRetryResponse;
  }],
  ['DELETE', /^\/api\/alerts\/history\/(\d+)$/, (m) => { store.history.remove(Number(m[1])); return { status: 'ok' }; }],
  ['DELETE', /^\/api\/alerts\/history$/, () => { store.history.items = []; return { status: 'ok' }; }],
  ['GET', /^\/api\/alerts\/maintenance$/, () => maintenanceState()],
  ['POST', /^\/api\/alerts\/maintenance$/, (_m, _q, b) => {
    if (b?.until) store.sessions.push({
      session_id: `demo-${Date.now()}`, reason: 'Started from the web UI', log_handling: 'silence_alerts',
      target_app: (b.target_app as string | null) ?? null, target_host: (b.target_host as string | null) ?? null,
      initiated_by: 'web', expires_at: String(b.until),
    });
    else store.sessions.splice(0);
    return maintenanceState();
  }],
  ['POST', /^\/api\/alerts\/maintenance\/schedules$/, (_m, _q, b) => {
    store.schedules.splice(0, store.schedules.length, ...((b?.schedules as MaintenanceSchedule[]) || []));
    return maintenanceState();
  }],
  ['DELETE', /^\/api\/alerts\/maintenance\/sessions\/([^/]+)$/, (m) => {
    const i = store.sessions.findIndex((x) => x.session_id === decodeURIComponent(m[1]));
    if (i >= 0) store.sessions.splice(i, 1);
    return maintenanceState();
  }],
  ['POST', /^\/api\/alerts\/maintenance\/sessions\/([^/]+)\/extend$/, (m, _q, b) => {
    const sess = found(store.sessions.find((x) => x.session_id === decodeURIComponent(m[1])));
    sess.expires_at = new Date(Date.parse(sess.expires_at) + Number(b?.minutes || 60) * 60_000).toISOString();
    return maintenanceState();
  }],
  ['PUT', /^\/api\/drop-rules\/(\d+)$/, (m, _q, b) => {
    // As the server does: a new expression drops the log pattern it was made from
    const rule = found(store.dropRules.get(Number(m[1])));
    const body = { ...(b || {}) };
    const changed = ('message_pattern' in body && body.message_pattern !== rule.message_pattern) || ('is_regex' in body && body.is_regex !== rule.is_regex);
    return found(store.dropRules.update(rule.id, changed ? { ...body, pattern_template: null } : body));
  }],
  ...crud('/api/drop-rules', store.dropRules, (b) => ({
    name: null, source_pattern: null, app_pattern: null, message_pattern: '', is_regex: false, is_enabled: true, severity_threshold: null, pattern_template: null,
    ...b, dropped_count: 0, created_at: nowIso(), display_order: store.dropRules.items.length,
  })),
  ['PUT', /^\/api\/drop-rules\/reorder$/, (_m, _q, b) => store.dropRules.reorder((b?.rule_ids as number[]) || [])],
  ['POST', /^\/api\/drop-rules\/reset$/, () => {
    store.dropRules.items.forEach((r) => store.dropRules.update(r.id, { dropped_count: 0 }));
    return { status: 'ok' };
  }],
  ['POST', /^\/api\/drop-rules\/(\d+)\/reset$/, (m) => found(store.dropRules.update(Number(m[1]), { dropped_count: 0 }))],
  ['GET', /^\/api\/drop-rules\/export$/, () => ({ rules: store.dropRules.items })],
  ['GET', /^\/api\/drop-rules\/(\d+)\/export$/, (m) => ({ rules: [found(store.dropRules.get(Number(m[1])))] })],
  ['POST', /^\/api\/drop-rules\/import$/, (_m, _q, b) => importRules(b, (r) => store.dropRules.add({ ...r, dropped_count: 0, created_at: nowIso() }))],
  ['GET', /^\/api\/drop-rules\/presets$/, () => store.DROP_PRESETS],
  ['POST', /^\/api\/drop-rules\/presets\/([^/]+)\/install$/, (m) => {
    const { id: _id, category: _c, description: _d, is_custom: _x, ...p } = found(store.DROP_PRESETS.find((x) => x.id === decodeURIComponent(m[1])));
    return store.dropRules.add({ ...p, is_enabled: true, pattern_template: null, dropped_count: 0, created_at: nowIso(), display_order: store.dropRules.items.length });
  }],
  ['POST', /^\/api\/drop-rules\/test$/, (_m, _q, b) => {
    const pattern = String(b?.message_pattern || '');
    const sample = String(b?.sample_message || b?.test_message || b?.message || '');
    try {
      return { matched: b?.is_regex ? new RegExp(pattern).test(sample) : sample.toLowerCase().includes(pattern.toLowerCase()), error: null } satisfies G.DropRuleTestResponse;
    } catch (e) {
      return { matched: false, error: String((e as Error).message) } satisfies G.DropRuleTestResponse;
    }
  }],
  ['POST', /^\/api\/drop-rules\/preview$/, (_m, _q, b) => {
    const message = messageMatcher(String(b?.message_pattern ?? '*'), Boolean(b?.is_regex), true);
    if (typeof message === 'string') return { ...previewRule(() => false), checked: 0, error: message };
    const threshold = b?.severity_threshold as number | null | undefined;
    return previewRule((l) =>
      patternListMatches(b?.source_pattern, l.source_alias, l.source_ip) &&
      patternListMatches(b?.app_pattern, l.app_name) &&
      (threshold === null || threshold === undefined || l.severity >= threshold) &&
      message(l.message));
  }],
  ...crud('/api/severity-rules', store.severityRules, (b) => ({
    name: '', source_pattern: null, app_pattern: null, message_pattern: '*', is_regex: false, sent_severity: null, new_severity: 6, is_enabled: true,
    ...b, changed_count: 0, created_at: nowIso(), display_order: store.severityRules.items.length,
  })),
  ['PUT', /^\/api\/severity-rules\/reorder$/, (_m, _q, b) => store.severityRules.reorder((b?.rule_ids as number[]) || [])],
  ['POST', /^\/api\/severity-rules\/reset$/, () => {
    store.severityRules.items.forEach((r) => store.severityRules.update(r.id, { changed_count: 0 }));
    return { status: 'ok' };
  }],
  ['POST', /^\/api\/severity-rules\/(\d+)\/reset$/, (m) => found(store.severityRules.update(Number(m[1]), { changed_count: 0 }))],
  ['GET', /^\/api\/severity-rules\/export$/, () => ({ rules: store.severityRules.items })],
  ['GET', /^\/api\/severity-rules\/(\d+)\/export$/, (m) => ({ rules: [found(store.severityRules.get(Number(m[1])))] })],
  ['POST', /^\/api\/severity-rules\/import$/, (_m, _q, b) => importRules(b, (r) => store.severityRules.add({ ...r, changed_count: 0, created_at: nowIso() }))],
  // The first enabled rule that matches the line as sent, when it gives the line its stored severity
  ['POST', /^\/api\/severity-rules\/match$/, (_m, _q, b) => {
    const sent = Number(b?.sent_severity);
    const rule = store.severityRules.items.filter((r) => r.is_enabled).find((r) => {
      const message = messageMatcher(r.message_pattern, r.is_regex, true);
      return typeof message !== 'string' &&
        patternListMatches(r.source_pattern, b?.source_alias as string, b?.source_ip as string) &&
        patternListMatches(r.app_pattern, b?.app_name as string) &&
        (r.sent_severity === null || r.sent_severity === sent) &&
        message(String(b?.message ?? ''));
    });
    return rule && rule.new_severity === Number(b?.severity) && sent !== rule.new_severity
      ? { rule_id: rule.id, rule_name: rule.name }
      : { rule_id: null, rule_name: null };
  }],
  ['POST', /^\/api\/severity-rules\/preview$/, (_m, _q, b) => {
    const message = messageMatcher(String(b?.message_pattern ?? '*'), Boolean(b?.is_regex), true);
    if (typeof message === 'string') return { ...previewRule(() => false), checked: 0, error: message };
    const sent = b?.sent_severity as number | null | undefined;
    return previewRule((l) =>
      patternListMatches(b?.source_pattern, l.source_alias, l.source_ip) &&
      patternListMatches(b?.app_pattern, l.app_name) &&
      (sent === null || sent === undefined || l.severity === sent) &&
      message(l.message));
  }],
  ...crud('/api/saved-views', store.savedViews, (b) => ({ name: '', query_params: {}, is_pinned: false, ...b, created_at: nowIso() })),
  ...crud('/api/notifications/channels', store.channels, (b) => ({ name: '', url: '', is_enabled: true, ...b, created_at: nowIso(), updated_at: nowIso() })),
  ['POST', /^\/api\/notifications\/(test|digest\/send)$/, () => { throw notInDemo('Sending notifications'); }],
  ['GET', /^\/api\/tokens$/, () => store.tokens.items],
  ['POST', /^\/api\/tokens$/, (_m, _q, b) => {
    const prefix = `lsk_${Math.random().toString(16).slice(2, 6)}`;
    const token = store.tokens.add({ name: String(b?.name || 'New token'), scopes: (b?.scopes as string[]) || [], token_prefix: prefix, created_at: nowIso(), expires_at: (b?.expires_at as string) ?? null, last_used_at: null, created_by: 'admin' });
    return { token, raw_token: `${prefix}_demo-token-not-valid-anywhere` };
  }],
  ['PATCH', /^\/api\/tokens\/(\d+)$/, (m, _q, b) => found(store.tokens.update(Number(m[1]), b || {}))],
  ['DELETE', /^\/api\/tokens\/(\d+)$/, (m) => { store.tokens.remove(Number(m[1])); return { status: 'ok' }; }],
  // Last seen a few seconds ago, worked out per request so the demo's times stay current
  ['GET', /^\/api\/docker\/hosts$/, () => store.dockerHosts.items.map((h) => ({ ...h, last_seen: h.is_connected ? secondsAgo(2) : null }))],
  ...crud('/api/docker/hosts', store.dockerHosts, (b) => ({
    name: '', url: '', source_alias: '', enabled: true, tls_enabled: false, ca_cert: null, client_cert: null, has_client_key: false, key_warnings: [],
    verify_hostname: true, exclude_containers: '', ...b,
    created_at: nowIso(), updated_at: nowIso(), is_connected: false, active_containers: 0, last_error: 'The demo cannot connect to Docker hosts.', last_activity: null, latency_ms: null,
  })),
  ['POST', /^\/api\/docker\/hosts\/test$/, () => { throw notInDemo('Testing a Docker connection'); }],
  ['GET', /^\/api\/system\/storage\/top-sources$/, () => {
    const now = Date.now();
    const since = new Date(Math.floor(now / 3_600_000) * 3_600_000 - 23 * 3_600_000).toISOString();
    const hosts = [['docker-vm', 41_200], ['opnsense', 18_950], ['pve-node1', 7_400], ['truenas', 5_120], ['pihole', 3_870]];
    const apps = [['filterlog', 16_300], ['nginx', 12_800], ['traefik', 9_950], ['pvedaemon', 4_200], ['smartd', 1_150]];
    const row = ([name, count]: (string | number)[]) => ({ name: String(name), count: Number(count) });
    return { as_of: new Date(now - 2 * 60_000).toISOString(), since, total: 81_430, hosts: hosts.map(row), apps: apps.map(row) } satisfies G.TopSourcesResponse;
  }],
  ['GET', /^\/api\/system\/storage\/insights$/, () => {
    const days = Number(settings.retention_days) || 14;
    // A steady week with a busier weekend, and a firewall that grows noisier towards today
    const dayList = Array.from({ length: days }, (_v, i) => {
      const d = new Date(Date.now() - (days - 1 - i) * 86400_000);
      return { day: d.toISOString().slice(0, 10), weekend: d.getUTCDay() === 0 || d.getUTCDay() === 6, i };
    });
    const wave = (i: number, k: number) => 1 + 0.15 * Math.sin(i * 1.3 + k);
    const hostNames = ['docker-vm', 'opnsense', 'pve-node1', 'truenas', 'pihole'];
    const appNames = ['filterlog', 'nginx', 'traefik', 'pvedaemon', 'smartd'];
    const hostBase = [41_000, 17_000, 7_400, 5_100, 3_900];
    const series = (names: string[], base: number[], other: number) => ({
      names,
      days: dayList.map(({ day, weekend, i }) => ({
        day,
        counts: base.map((b, k) => Math.round(b * wave(i, k) * (weekend ? 1.2 : 1) * (k === 1 ? 1 + i / days : 1))),
        other: Math.round(other * wave(i, 7)),
      })),
    });
    const hosts = series(hostNames, hostBase, 2_600);
    const total = (d: { counts: number[]; other: number }) => d.counts.reduce((a, b) => a + b, 0) + d.other;
    return {
      as_of: new Date(Date.now() - 60_000).toISOString(),
      timezone: 'Europe/London',
      days: hosts.days.map((d, i) => {
        const t = total(d);
        return { day: d.day, by_severity: [0, 0, Math.round(t * 0.002), Math.round(t * 0.03 * wave(i, 3)), Math.round(t * 0.08), Math.round(t * 0.1), Math.round(t * 0.74), Math.round(t * 0.05)] };
      }),
      day_files: hosts.days.map((d, i) => ({ day: d.day, state: i === days - 1 ? 'open' : 'sealed', logs: total(d), size_bytes: total(d) * 360 })),
      hosts,
      apps: series(appNames, [16_000, 12_500, 9_900, 4_200, 1_100], 30_000),
      host_problems: {
        names: ['opnsense', 'truenas', 'docker-vm'],
        days: dayList.map(({ day, i }) => ({ day, errors: [Math.round(40 + i * 9), 12, 30], warnings: [Math.round(300 * wave(i, 1)), Math.round(60 + i * 14), 210] })),
      },
      busy_hours: Array.from({ length: 7 }, (_d, d) =>
        Array.from({ length: 24 }, (_h, h) => Math.round((h === 3 ? 9_000 : 1_500 + 2_500 * Math.sin((Math.PI * h) / 24)) * (d >= 5 ? 1.25 : 1)))),
      drops: {
        rules: [{ id: 1, name: 'Firewall pass lines' }, { id: 2, name: 'Health checks' }],
        days: dayList.map(({ day, i }) => ({ day, counts: [Math.round(22_000 * wave(i, 2)), Math.round(5_400 * wave(i, 4))], other: 0 })),
      },
      earlier_logs: 0,
    } satisfies G.StorageInsightsResponse;
  }],
  // The demo's devices all have aliases, so none is shown by a name it reported itself
  ['GET', /^\/api\/aliases\/self-reported$/, () => ({ hosts: [], truncated: false, limit: 200 }) satisfies G.SelfReportedHostsResponse],
  ['GET', /^\/api\/aliases$/, () => store.aliases.map((a, i) => ({
    ...a,
    addresses: a.addresses.map((ad, j) => ({ ...ad, last_seen: secondsAgo(3 + i * 11 + j * 40) })),
    certificates: a.certificate_names.map((name) => ({ name, last_seen: secondsAgo(3 + i * 11) })),
    last_seen: secondsAgo(3 + i * 11),
  }) satisfies G.HostAliasResponse)],
  // Every demo source is sending, so none is already quiet; names are matched exactly or by prefix*
  ['POST', /^\/api\/alerts\/silence\/sources$/, (_m, _q, body) => {
    const req = body as G.SilencePreviewRequest;
    const wanted = (req.filter_host || '').split(',').map((p) => p.trim().toLowerCase()).filter(Boolean);
    const matches = (...names: string[]) =>
      wanted.length === 0 ||
      wanted.some((p) => names.some((n) => (p.endsWith('*') ? n.toLowerCase().startsWith(p.slice(0, -1)) : n.toLowerCase() === p)));
    const hosts: G.SilencePreviewSource[] = [
      ...store.aliases.map((a, i) => ({ a, i })).filter(({ a }) => matches(a.alias, ...a.addresses.map((ad) => ad.ip)))
        .map(({ a, i }) => ({ name: a.alias, kind: 'alias' as const, app: null, last_seen: secondsAgo(3 + i * 11), quiet: false })),
      ...store.dockerHosts.items.filter((h) => h.enabled && matches(h.name, h.source_alias))
        .map((h) => ({ name: h.name, kind: 'docker' as const, app: null, last_seen: secondsAgo(2), quiet: false })),
    ];
    const apps = (req.filter_app || '').split(',').map((p) => p.trim()).filter(Boolean);
    const sources = apps.length === 0 ? hosts : wanted.length === 0
      ? apps.map((app) => ({ name: app, kind: 'app' as const, app, last_seen: null, quiet: null }))
      : hosts.flatMap((h) => apps.map((app) => ({ ...h, app, last_seen: null, quiet: null })));
    return { sources } satisfies G.SilencePreviewResponse;
  }],
  // A save without an id adds the addresses to the host of that name, as the server does
  ['POST', /^\/api\/aliases$/, (_m, _q, b) => {
    const req = b as G.HostAliasCreate;
    const ips = [...new Set((req.ips ?? []).map((ip) => ip.trim()))];
    const named = store.aliases.find((a) => (req.id != null ? a.id === req.id : a.alias.toLowerCase() === req.alias.trim().toLowerCase()));
    const held = store.aliases.find((a) => a !== named && a.addresses.some((ad) => ips.includes(ad.ip)));
    if (held) throw new DemoHttpError(409, `${ips.find((ip) => held.addresses.some((ad) => ad.ip === ip))} already belongs to the host alias '${held.alias}'. Remove it there first.`);
    // Certificate names compare without letter case
    const keepNames = req.id != null ? [] : (named?.certificate_names ?? []);
    const names = [...keepNames];
    for (const raw of req.certificate_names ?? []) {
      const name = raw.trim();
      if (name && !names.some((n) => n.toLowerCase() === name.toLowerCase())) names.push(name);
    }
    const heldName = store.aliases.find((a) => a !== named && a.certificate_names.some((n) => names.some((m) => m.toLowerCase() === n.toLowerCase())));
    if (heldName) throw new DemoHttpError(409, `The certificate name '${heldName.certificate_names.find((n) => names.some((m) => m.toLowerCase() === n.toLowerCase()))}' already belongs to the host alias '${heldName.alias}'. Remove it there first.`);
    const keep = req.id != null ? [] : (named?.addresses ?? []);
    const entry: store.StoredAlias = {
      id: named?.id ?? Math.max(0, ...store.aliases.map((a) => a.id)) + 1,
      alias: req.id != null || !named ? req.alias.trim() : named.alias,
      notes: req.id == null && named && !req.notes ? named.notes : (req.notes ?? null),
      created_at: named?.created_at ?? nowIso(),
      addresses: [...keep, ...ips.filter((ip) => !keep.some((ad) => ad.ip === ip)).map((ip) => ({
        ip, created_at: named?.addresses.find((ad) => ad.ip === ip)?.created_at ?? nowIso(),
      }))],
      certificate_names: names,
    };
    store.setAliases([...store.aliases.filter((a) => a.id !== entry.id), entry]);
    return {
      ...entry, addresses: entry.addresses.map((ad) => ({ ...ad, last_seen: null })),
      certificates: entry.certificate_names.map((name) => ({ name, last_seen: null })), last_seen: null,
    } satisfies G.HostAliasResponse;
  }],
  ['DELETE', /^\/api\/aliases\/(\d+)$/, (m) => { store.setAliases(store.aliases.filter((a) => a.id !== Number(m[1]))); return { status: 'ok' }; }],
  ['GET', /^\/api\/system\/storage$/, () => {
    const count = logs.length * 40;
    const days = Number(settings.retention_days) || 14;
    // One file per UTC day: today's open, the rest sealed, each holding an even share of the logs
    const logFiles = Array.from({ length: days }, (_v, i) => {
      const start = new Date(Date.now() - i * 86400_000);
      start.setUTCHours(0, 0, 0, 0);
      const day = start.toISOString().slice(0, 10);
      return {
        day, file_name: `logs-${day}-UTC.db`, state: i === 0 ? 'open' : 'sealed', logs: Math.round(count / days),
        size_bytes: Math.round((count / days) * 360), expires_at: new Date(start.getTime() + (days + 1) * 86400_000).toISOString(),
      };
    });
    const dayBytes = logFiles.reduce((sum, f) => sum + f.size_bytes, 0);
    return {
      db_size_bytes: dayBytes + 24e6, main_db_size_bytes: 24e6, day_files_size_bytes: dayBytes, log_files: logFiles,
      retention_days: days, disk_free_bytes: 394e9, disk_total_bytes: 1e12, total_logs_count: count, backups_size_bytes: 0,
      backups_count: 0, history: storage,
    } satisfies G.StorageOverviewResponse;
  }],
  ['GET', /^\/api\/maintenance\/prune\/preview$/, (_m, q) => ({
    retention_days: Number(q.get('retention_days') || settings.retention_days),
    cutoff: new Date(Date.now() - Number(q.get('retention_days') || settings.retention_days) * 86400_000).toISOString(),
    logs: 0, history_alerts: 0, history_on_demand: 0, history_digests: 0, history_maintenance: 0, history_total: 0, metrics: 0, ai_audit: 0, total: 0,
    last_cleanup_at: new Date(Date.now() - 5 * 3600_000).toISOString(), next_cleanup_at: new Date(Date.now() + 19 * 3600_000).toISOString(),
  }) satisfies G.PrunePreviewResponse],
  ['POST', /^\/api\/maintenance\/prune$/, () => { throw notInDemo('Database maintenance'); }],
  // No archives: a download link would leave the demo for a file it cannot serve
  ['GET', /^\/api\/system\/backups$/, () => ({ backups: [], total_size_bytes: 0 }) satisfies G.BackupListResponse],
  ['GET', /^\/api\/system\/backups\/current$/, () => ({
    state: 'idle', stage: null, done: 0, total: 0, filename: null, size_bytes: null, error: null, started_at: null, finished_at: null,
  }) satisfies G.BackupJobResponse],
  ['GET', /^\/api\/system\/backups\/schedule$/, () => ({
    enabled: false,
    frequency: 'weekly',
    day_of_week: 0,
    schedule_time: '03:00',
    keep_count: 4,
    include_logs: false,
    last_run: null,
    last_status: null,
    last_error: null,
    last_filename: null,
  }) satisfies G.BackupScheduleResponse],
  ['PUT', /^\/api\/system\/backups\/schedule$/, () => { throw notInDemo('Scheduled backups'); }],
  ['POST', /^\/api\/system\/backups$/, () => { throw notInDemo('Database backups'); }],
  ['DELETE', /^\/api\/system\/backups\/.+$/, () => { throw notInDemo('Database backups'); }],
  ['POST', /^\/api\/config\/export$/, () => { throw notInDemo('Configuration export'); }],
  ['POST', /^\/api\/config\/import\/preview$/, () => { throw notInDemo('Configuration import'); }],
  ['POST', /^\/api\/config\/import$/, () => { throw notInDemo('Configuration import'); }],
  ['GET', /^\/api\/system\/recovery$/, () => ({
    status: 'ready', app_version: DEMO_VERSION, stage: null, from_schema: null, target_schema: null, current_schema: null,
    from_release: null, target_release: null, current_release: null, failed_at: null, error: null, backup_filename: null,
    backup_available: false, disk_free_bytes: null, disk_total_bytes: null, database_size_bytes: null, backup_needed_bytes: null,
    backup_floor_bytes: null, server_timezone: settings.server_timezone,
  }) satisfies G.RecoveryResponse],
  ['GET', /^\/api\/system\/legacy-logs$/, () => ({
    status: 'ready', stage: null, count: null, oldest: null, newest: null, converted: 0, keep_needed_bytes: null,
    delete_needed_bytes: null, free_bytes: null, error: null, server_timezone: settings.server_timezone,
  }) satisfies G.LegacyLogsResponse],
  ['POST', /^\/api\/system\/legacy-logs\/[^/]+$/, () => { throw notInDemo('Logs from before 1.4.0'); }],
];

/** Whether the demo answers this method and path (used by the drift test). */
export function hasRoute(method: string, path: string): boolean {
  if (method === 'POST' && (path === '/api/ai/diagnose/stream' || /^\/api\/ai\/audit\/\d+\/follow-up\/stream$/.test(path))) return true;
  return ROUTES.some(([m, re]) => m === method && re.test(path));
}

export function handle(method: string, url: URL, body: Body): unknown {
  for (const [m, re, fn] of ROUTES) {
    if (m !== method) continue;
    const match = url.pathname.match(re);
    if (match) return fn(match, url.searchParams, body);
  }
  if (method === 'GET') throw new DemoHttpError(404, 'Not found in the demo');
  throw notInDemo('This action');
}

// ---- Streamed AI answers (SSE bodies) ----

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const frame = (event: unknown) => `data: ${JSON.stringify(event)}\n\n`;

function sseResponse(produce: (send: (event: unknown) => void) => Promise<void>): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    async start(controller) {
      await produce((event) => controller.enqueue(encoder.encode(frame(event))));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

export function streamDiagnosis(body: Body): Response {
  const model = String(settings.ai_model);
  return sseResponse(async (send) => {
    send({ stage: 'init', model } satisfies AiDiagnosisStreamEvent);
    await sleep(300);
    send({ stage: 'calling', model } satisfies AiDiagnosisStreamEvent);
    await sleep(900 + Math.random() * 600);
    const result = diagnose(body);
    const answer = [
      `## Summary\n${result.summary}`,
      `## Root Cause Analysis\n${result.root_cause}`,
      `## Actionable Remediation\n${result.remediation}`,
    ].join('\n\n');
    for (const word of answer.match(/\S+\s*/g) || []) {
      send({ stage: 'delta', content: word } satisfies AiDiagnosisStreamEvent);
      await sleep(15 + Math.random() * 30);
    }
    send({ stage: 'complete', result } satisfies AiDiagnosisStreamEvent);
  });
}

export function streamFollowUp(auditId: number, body: Body): Response {
  const model = String(settings.ai_model);
  const thread = conversations.get(auditId) || [];
  const now = () => new Date().toISOString();
  thread.push({ id: nextMessageId++, role: 'user', content: String(body?.message || ''), tokens_used: 0, model, created_at: now() });
  const answer = FOLLOW_UPS[Math.floor(thread.length / 2) % FOLLOW_UPS.length];
  return sseResponse(async (send) => {
    send({ stage: 'init', model } satisfies AiFollowUpStreamEvent);
    send({ stage: 'calling', model } satisfies AiFollowUpStreamEvent);
    await sleep(700);
    for (const word of answer.match(/\S+\s*/g) || []) {
      send({ stage: 'delta', content: word } satisfies AiFollowUpStreamEvent);
      await sleep(25 + Math.random() * 40);
    }
    const message: AiConversationMessage = { id: nextMessageId++, role: 'assistant', content: answer, tokens_used: 420, model, created_at: now() };
    thread.push(message);
    conversations.set(auditId, thread);
    send({
      stage: 'complete',
      result: { message, tokens_in: 1210, tokens_out: 260, tokens_thoughts: 0, tokens_used: 1470, model_used: model, turn_count: Math.floor(thread.length / 2), max_turns: 10 },
    } satisfies AiFollowUpStreamEvent);
  });
}


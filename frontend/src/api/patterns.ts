import { apiFetch } from './client.ts';
import {
  LogFilterParams,
  PatternDetailResponse,
  PatternListResponse,
} from '../types.ts';
import { appFilterList, hostFilterList } from '../utils/filters.ts';

export type PatternSortField = 'count' | 'last_seen' | 'first_seen' | 'severity';

export interface FetchPatternsParams extends LogFilterParams {
  sort?: PatternSortField;
  order?: 'asc' | 'desc';
  /** Only patterns first seen on any host in the last 24 hours. */
  new_only?: boolean;
}

export async function fetchPatterns(
  params: FetchPatternsParams = {},
  options: { signal?: AbortSignal } = {},
): Promise<PatternListResponse> {
  const sp = new URLSearchParams();
  if (params.query?.trim()) sp.set('query', params.query.trim());
  if (params.severity_max !== undefined && params.severity_max !== null) {
    sp.set('severity_max', String(params.severity_max));
  }
  const hosts = hostFilterList(params);
  if (hosts.length > 0) sp.set('source', hosts.join(','));
  const apps = appFilterList(params);
  if (apps.length > 0) sp.set('app_name', apps.join(','));
  if (params.from) sp.set('from', params.from);
  if (params.to) sp.set('to', params.to);
  if (params.sort) sp.set('sort', params.sort);
  if (params.order) sp.set('order', params.order);
  if (params.new_only) sp.set('new_only', 'true');
  if (params.limit !== undefined) sp.set('limit', String(params.limit));
  if (params.offset !== undefined) sp.set('offset', String(params.offset));

  const qs = sp.toString();
  return apiFetch<PatternListResponse>(
    `/api/patterns${qs ? `?${qs}` : ''}`,
    options.signal ? { signal: options.signal } : {},
  );
}

export async function fetchPatternDetail(
  patternId: number,
  options: { signal?: AbortSignal } = {},
): Promise<PatternDetailResponse> {
  return apiFetch<PatternDetailResponse>(
    `/api/patterns/${patternId}`,
    options.signal ? { signal: options.signal } : {},
  );
}

/** Longest message pattern a drop rule takes (DropRuleCreate.message_pattern). */
const MAX_DROP_PATTERN_LENGTH = 1000;
const WILDCARD = '<*>';

function escapeRegex(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** The most words the miner keeps from a line (pattern_miner.MAX_TOKENS): a longer line's template has its first words only. */
const MAX_TEMPLATE_WORDS = 80;

/**
 * The drop rule that matches a Drain template's lines: a regular expression of its words in order,
 * each `<*>` standing for the rest of a word (`\S+`) and any run of spaces or tabs between words
 * (`\s+`). Regular expressions are matched case-insensitively and against the whole message, so
 * `^` is the start of its first line, the line patterns are mined from, and the expression ends
 * with that line, so a longer line or a longer last word does not match. A JSON line's template
 * comes from its message field, inside the line, so it runs from that field's opening quote to its
 * closing quote or first escaped line break. Words are left off the end while the expression is
 * longer than a rule takes, and then the end is open, as it is for a template of as many words as
 * the miner keeps. A template with no fixed word matches every message: it gives the plain `*`,
 * which the dialog asks about.
 */
export function templateToDropRule(template: string, sampleMessage = ''): { pattern: string; isRegex: boolean } {
  const words = template.split(' ').filter((word) => word !== '');
  if (!words.some((word) => word.replaceAll(WILDCARD, '') !== '')) return { pattern: '*', isRegex: false };
  const firstLine = sampleMessage.split('\n', 1)[0].trim();
  const json = firstLine.startsWith('{') && firstLine.endsWith('}');
  const parts = words.map((word) => word.split(WILDCARD).map(escapeRegex).join('\\S+'));
  const start = json ? '"\\s*' : '^\\s*';
  const end = json ? '\\s*(?=\\\\[nr]|")' : '[^\\S\\n]*(?:\\n|$)';
  const closed = words.length < MAX_TEMPLATE_WORDS && start.length + parts.join('\\s+').length + end.length <= MAX_DROP_PATTERN_LENGTH;
  if (closed) return { pattern: start + parts.join('\\s+') + end, isRegex: true };
  while (parts.length > 1 && start.length + parts.join('\\s+').length > MAX_DROP_PATTERN_LENGTH) parts.pop();
  return { pattern: start + parts.join('\\s+'), isRegex: true };
}

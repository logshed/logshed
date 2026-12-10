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

/**
 * The drop rule that matches a Drain template's lines: a regular expression of its words in order,
 * each `<*>` standing for the rest of a word (`\S+`) and any run of spaces or tabs between words
 * (`\s+`), from the start of the message. Regular expressions are matched case-insensitively and
 * against the whole message, so `^` is the start of its first line, the line patterns are mined
 * from. A JSON line's template comes from its message field, inside the line, so it is not
 * anchored. Words are left off the end while the expression is longer than a rule takes: the
 * miner keeps only a line's first words too, so the rest is not anchored either. A template with
 * no fixed word matches every message: it gives the plain `*`, which the dialog asks about.
 */
export function templateToDropRule(template: string, sampleMessage = ''): { pattern: string; isRegex: boolean } {
  const words = template.split(' ').filter((word) => word !== '');
  if (!words.some((word) => word.replaceAll(WILDCARD, '') !== '')) return { pattern: '*', isRegex: false };
  const firstLine = sampleMessage.split('\n', 1)[0].trim();
  const json = firstLine.startsWith('{') && firstLine.endsWith('}');
  const parts = words.map((word) => word.split(WILDCARD).map(escapeRegex).join('\\S+'));
  const start = json ? '' : '^\\s*';
  while (parts.length > 1 && start.length + parts.join('\\s+').length > MAX_DROP_PATTERN_LENGTH) parts.pop();
  return { pattern: start + parts.join('\\s+'), isRegex: true };
}

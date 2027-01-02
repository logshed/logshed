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
  if (params.exclude_sources?.length) sp.set('exclude_source', params.exclude_sources.join(','));
  if (params.exclude_apps?.length) sp.set('exclude_app', params.exclude_apps.join(','));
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
/** The miner's placeholder for several words: a bracketed span, a JSON string value or a file path with spaces in it. */
const MULTI_WILDCARD = '<**>';

function escapeRegex(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** Log level words, as pattern_miner._LEVEL_TAGS: nearly every line has one, so they say nothing about a pattern. */
const LEVEL_TAGS = new Set([
  'trace', 'debug', 'dbg', 'info', 'inf', 'information', 'notice', 'warn', 'warning', 'wrn', 'error', 'err',
  'eror', 'fatal', 'ftl', 'critical', 'crit', 'alert', 'emerg', 'verbose', 'vrb',
]);

/**
 * Whether a template has a word that says something: not a level word (`Info:`), and one with no
 * placeholder, or with letters or digits beside it (`port=<*>`, not `<*>,`), as
 * pattern_miner._is_fixed_word. One without matches nearly any line of its length, so no drop rule
 * is offered for it.
 */
export function hasFixedWord(template: string): boolean {
  return template.split(' ').some((word) => {
    if (LEVEL_TAGS.has(word.replace(/^[[\]():]+|[[\]():]+$/g, '').toLowerCase())) return false;
    const rest = word.replaceAll(MULTI_WILDCARD, '').replaceAll(WILDCARD, '');
    return rest !== '' && (rest === word || /[\p{L}\p{N}]/u.test(rest));
  });
}

/** The most words the miner keeps from a line (pattern_miner.MAX_TOKENS): a longer line's template has its first words only. */
const MAX_TEMPLATE_WORDS = 80;

/**
 * One template word as a regular expression: `<*>` is the rest of a word, `[<**>]` a bracketed span,
 * `"<**>"` a quoted string (up to its closing quote, past escaped quotes), a bare `<**>` several words.
 */
function wordToRegex(word: string): string {
  const raw = word.split(MULTI_WILDCARD);
  const pieces = raw.map((piece) => piece.split(WILDCARD).map(escapeRegex).join('\\S+'));
  return pieces.reduce((out, piece, idx) => {
    const before = raw[idx - 1];
    const after = raw[idx];
    if (before.endsWith('[') && after.startsWith(']')) return out + '[^\\]]+' + piece;
    if (before.endsWith('"') && after.startsWith('"')) return out + '(?:[^"\\\\]|\\\\.)+' + piece;
    return out + '.+?' + piece;
  });
}

/**
 * The drop rule that matches a Drain template's lines: a regular expression of its words in order,
 * each `<*>` standing for the rest of a word (`\S+`), each `[<**>]` for a bracketed span with
 * spaces in it (`\[[^\]]+\]`), each `"<**>"` for a quoted string such as a JSON value
 * (`"(?:[^"\\]|\\.)+"`), each other `<**>` for as few words as reach the next fixed word
 * (`.+?`), and any run of spaces or tabs between words (`\s+`). The miner splits adjacent
 * brackets (`[481220][Some Title]`) into two words, so a word starting with `[` after a bracket or
 * a placeholder may follow it with no space (`\s*`). Regular expressions are matched
 * case-insensitively and against the whole message, so `^` is the start of its first line, the line patterns are mined from, and the expression ends
 * with that line, so a longer line or a longer last word does not match. A JSON line's template
 * comes from its message field, inside the line, so it runs from that field's opening quote to its
 * closing quote or first escaped line break. Words are left off the end while the expression is
 * longer than a rule takes, and then the end is open, as it is for a template of as many words as
 * the miner keeps. A template with no fixed word matches every message: it gives the plain `*`,
 * which the dialog asks about. A pattern whose sample is empty (its log was deleted, and none has
 * come since) may be of either kind, so its expression starts and ends as either.
 */
export function templateToDropRule(template: string, sampleMessage?: string): { pattern: string; isRegex: boolean } {
  const words = template.split(' ').filter((word) => word !== '');
  if (!words.some((word) => word.replaceAll(MULTI_WILDCARD, '').replaceAll(WILDCARD, '') !== '')) {
    return { pattern: '*', isRegex: false };
  }
  const unknown = sampleMessage === '';
  const firstLine = (sampleMessage ?? '').split('\n', 1)[0].trim();
  const json = firstLine.startsWith('{') && firstLine.endsWith('}');
  const parts = words.map((word, idx) => {
    if (idx === 0) return wordToRegex(word);
    const prev = words[idx - 1];
    const adjacent = word.startsWith('[') && (prev.endsWith(']') || prev.endsWith(WILDCARD) || prev.endsWith(MULTI_WILDCARD));
    return (adjacent ? '\\s*' : '\\s+') + wordToRegex(word);
  });
  const start = unknown ? '(?:^|")\\s*' : json ? '"\\s*' : '^\\s*';
  const jsonEnd = '\\s*(?=\\\\[nr]|")';
  const lineEnd = '[^\\S\\n]*(?:\\n|$)';
  const end = unknown ? `(?:${jsonEnd}|${lineEnd})` : json ? jsonEnd : lineEnd;
  const closed = words.length < MAX_TEMPLATE_WORDS && start.length + parts.join('').length + end.length <= MAX_DROP_PATTERN_LENGTH;
  if (closed) return { pattern: start + parts.join('') + end, isRegex: true };
  while (parts.length > 1 && start.length + parts.join('').length > MAX_DROP_PATTERN_LENGTH) parts.pop();
  return { pattern: start + parts.join(''), isRegex: true };
}

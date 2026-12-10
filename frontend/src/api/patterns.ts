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

/**
 * Convert a Drain template (using `<*>` placeholders) into a plain-text drop-rule
 * wildcard pattern (`*`). Replaces `[` and `]` with `?` when wildcards are present
 * so fnmatch does not treat them as character classes.
 */
export function templateToDropPattern(template: string): string {
  if (!template || template === '<*>') return '*';
  let out = template.replaceAll('<*>', '*');
  out = out.replace(/\*(?:\s*\*)+/g, '*');
  if (out.includes('*') || out.includes('?')) {
    out = out.replace(/\[/g, '?').replace(/\]/g, '?');
  }
  return out.trim() || '*';
}

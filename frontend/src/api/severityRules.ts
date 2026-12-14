import { apiFetch, apiFetchBlob } from './client.ts';
import {
  RulePreviewResponse,
  SeverityRule,
  SeverityRuleCreate,
  SeverityRuleMatchRequest,
  SeverityRuleMatchResponse,
  SeverityRulePreviewRequest,
  SeverityRuleUpdate,
} from '../types.ts';

export async function fetchSeverityRules(): Promise<SeverityRule[]> {
  return apiFetch<SeverityRule[]>('/api/severity-rules');
}

export async function createSeverityRule(data: SeverityRuleCreate): Promise<SeverityRule> {
  return apiFetch<SeverityRule>('/api/severity-rules', { method: 'POST', body: JSON.stringify(data) });
}

export async function updateSeverityRule(id: number, data: SeverityRuleUpdate): Promise<SeverityRule> {
  return apiFetch<SeverityRule>(`/api/severity-rules/${id}`, { method: 'PUT', body: JSON.stringify(data) });
}

export async function deleteSeverityRule(id: number): Promise<{ status: string }> {
  return apiFetch<{ status: string }>(`/api/severity-rules/${id}`, { method: 'DELETE' });
}

/** The enabled severity rule that changed a stored line's sent severity into its stored one (nulls when none does). */
export async function matchSeverityRule(data: SeverityRuleMatchRequest): Promise<SeverityRuleMatchResponse> {
  return apiFetch<SeverityRuleMatchResponse>('/api/severity-rules/match', { method: 'POST', body: JSON.stringify(data) });
}

/** How many stored logs of the last 24 hours the rule would have matched (409 while another check runs). */
export async function previewSeverityRule(data: SeverityRulePreviewRequest): Promise<RulePreviewResponse> {
  return apiFetch<RulePreviewResponse>('/api/severity-rules/preview', { method: 'POST', body: JSON.stringify(data) });
}

export async function resetAllSeverityRuleCounters(): Promise<{ status: string; detail?: string }> {
  return apiFetch<{ status: string; detail?: string }>('/api/severity-rules/reset', { method: 'POST' });
}

export async function resetSeverityRuleCounter(id: number): Promise<SeverityRule> {
  return apiFetch<SeverityRule>(`/api/severity-rules/${id}/reset`, { method: 'POST' });
}

export async function exportAllSeverityRules(): Promise<Blob> {
  return apiFetchBlob('/api/severity-rules/export');
}

export async function exportSingleSeverityRule(ruleId: number): Promise<Blob> {
  return apiFetchBlob(`/api/severity-rules/${ruleId}/export`);
}

export async function importSeverityRules(
  data: object
): Promise<{ imported: number; skipped: number; errors: string[] }> {
  return apiFetch<{ imported: number; skipped: number; errors: string[] }>('/api/severity-rules/import', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function reorderSeverityRules(ruleIds: number[]): Promise<SeverityRule[]> {
  return apiFetch<SeverityRule[]>('/api/severity-rules/reorder', {
    method: 'PUT',
    body: JSON.stringify({ rule_ids: ruleIds }),
  });
}

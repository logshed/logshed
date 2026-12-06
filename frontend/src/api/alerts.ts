import { apiFetch, apiFetchBlob } from './client.ts';
import {
  AlertHistoryItem,
  AlertHistoryResponse,
  AlertHistoryRetryRequest,
  AlertHistoryRetryResponse,
  AlertPreset,
  AlertRule,
  AlertRuleCreate,
  AlertRuleUpdate,
  AlertPreviewRequest,
  AlertTestRequest,
  AlertTestResponse,
  MaintenanceLogHandling,
  MaintenanceSchedule,
  MaintenanceWindowResponse,
  RulePreviewResponse,
  SilencePreviewRequest,
  SilencePreviewResponse,
} from '../types.ts';

export async function fetchAlertRules(): Promise<AlertRule[]> {
  return apiFetch<AlertRule[]>('/api/alerts/rules');
}

export async function createAlertRule(data: AlertRuleCreate): Promise<AlertRule> {
  return apiFetch<AlertRule>('/api/alerts/rules', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function updateAlertRule(id: number, data: AlertRuleUpdate): Promise<AlertRule> {
  return apiFetch<AlertRule>('/api/alerts/rules/' + id, {
    method: 'PUT',
    body: JSON.stringify(data),
  });
}

export async function resetAlertRuleCounter(id: number): Promise<AlertRule> {
  return apiFetch<AlertRule>(`/api/alerts/rules/${id}/reset`, { method: 'POST' });
}

export async function resetAllAlertRuleCounters(): Promise<{ status: string; detail?: string }> {
  return apiFetch<{ status: string; detail?: string }>('/api/alerts/rules/reset', { method: 'POST' });
}

export async function deleteAlertRule(id: number): Promise<{ status: string }> {
  return apiFetch<{ status: string }>('/api/alerts/rules/' + id, {
    method: 'DELETE',
  });
}

export async function testAlertRule(data: AlertTestRequest): Promise<AlertTestResponse> {
  return apiFetch<AlertTestResponse>('/api/alerts/test', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

/** How many stored logs of the last 24 hours the rule would have matched (409 while another check runs). */
export async function previewAlertRule(data: AlertPreviewRequest): Promise<RulePreviewResponse> {
  return apiFetch<RulePreviewResponse>('/api/alerts/preview', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

/** The sources a quiet-source rule with these hosts, apps and window would watch, and when each last sent a log. */
export async function previewSilenceSources(data: SilencePreviewRequest): Promise<SilencePreviewResponse> {
  return apiFetch<SilencePreviewResponse>('/api/alerts/silence/sources', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function fetchAlertPresets(): Promise<AlertPreset[]> {
  return apiFetch<AlertPreset[]>('/api/alerts/presets');
}

export async function installAlertPreset(
  presetId: string,
  channelId?: number | null,
  notify: boolean = true
): Promise<AlertRule> {
  return apiFetch<AlertRule>('/api/alerts/presets/' + encodeURIComponent(presetId) + '/install', {
    method: 'POST',
    body: JSON.stringify({ channel_id: notify ? (channelId ?? null) : null, notify }),
  });
}


export async function fetchAlertHistory(
  limit: number = 50,
  offset: number = 0,
  ruleId?: number
): Promise<AlertHistoryResponse> {
  let url = `/api/alerts/history?limit=${limit}&offset=${offset}`;
  if (ruleId !== undefined) {
    url += `&rule_id=${ruleId}`;
  }
  return apiFetch<AlertHistoryResponse>(url);
}

export async function fetchAlertHistoryItem(id: number): Promise<AlertHistoryItem> {
  return apiFetch<AlertHistoryItem>('/api/alerts/history/' + id);
}

export async function retryAlertHistoryAi(
  id: number,
  options?: AlertHistoryRetryRequest
): Promise<AlertHistoryRetryResponse> {
  const payload: AlertHistoryRetryRequest = {};
  if (options?.provider) payload.provider = options.provider;
  if (options?.model) payload.model = options.model;
  return apiFetch<AlertHistoryRetryResponse>(`/api/alerts/history/${id}/retry-ai`, {
    method: 'POST',
    ...(Object.keys(payload).length > 0 ? { body: JSON.stringify(payload) } : {}),
  });
}

export async function deleteAlertHistoryItem(id: number): Promise<{ status: string }> {
  return apiFetch<{ status: string }>('/api/alerts/history/' + id, {
    method: 'DELETE',
  });
}

export async function clearAlertHistory(): Promise<{ status: string }> {
  return apiFetch<{ status: string }>('/api/alerts/history', {
    method: 'DELETE',
  });
}

export async function exportAllAlertRules(): Promise<Blob> {
  return apiFetchBlob('/api/alerts/rules/export');
}

export async function exportSingleAlertRule(ruleId: number): Promise<Blob> {
  return apiFetchBlob(`/api/alerts/rules/${ruleId}/export`);
}

export async function importAlertRules(
  data: object
): Promise<{ imported: number; skipped: number; errors: string[] }> {
  return apiFetch<{ imported: number; skipped: number; errors: string[] }>('/api/alerts/rules/import', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function reorderAlertRules(ruleIds: number[]): Promise<AlertRule[]> {
  return apiFetch<AlertRule[]>('/api/alerts/rules/reorder', {
    method: 'PUT',
    body: JSON.stringify({ rule_ids: ruleIds }),
  });
}

export async function fetchMaintenanceWindow(): Promise<MaintenanceWindowResponse> {
  return apiFetch<MaintenanceWindowResponse>('/api/alerts/maintenance');
}

/** Starts a session ending at `until` with the given mode and targets, or ends every session when `until` is null. */
export async function setMaintenanceWindow(
  until: string | null,
  scope?: { log_handling: MaintenanceLogHandling; target_app: string | null; target_host: string | null }
): Promise<MaintenanceWindowResponse> {
  return apiFetch<MaintenanceWindowResponse>('/api/alerts/maintenance', {
    method: 'POST',
    body: JSON.stringify(until === null ? { until } : { until, ...scope }),
  });
}

export async function updateMaintenanceSchedules(
  schedules: MaintenanceSchedule[]
): Promise<MaintenanceWindowResponse> {
  return apiFetch<MaintenanceWindowResponse>('/api/alerts/maintenance/schedules', {
    method: 'POST',
    body: JSON.stringify({ schedules }),
  });
}

export async function deleteMaintenanceSession(
  sessionId: string
): Promise<MaintenanceWindowResponse> {
  return apiFetch<MaintenanceWindowResponse>(`/api/alerts/maintenance/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}


/** Moves the end of one active maintenance session later (60 minutes by default). */
export async function extendMaintenanceSession(
  sessionId: string,
  minutes: number = 60
): Promise<MaintenanceWindowResponse> {
  return apiFetch<MaintenanceWindowResponse>(
    `/api/alerts/maintenance/sessions/${encodeURIComponent(sessionId)}/extend`,
    {
      method: 'POST',
      body: JSON.stringify({ minutes }),
    }
  );
}

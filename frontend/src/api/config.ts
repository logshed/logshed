import { apiFetch, apiFetchBlob } from './client.ts';
import type { Narrow } from '../types.ts';
import type * as G from './generated.ts';

/** The parts of a configuration file, in the order an import applies them. */
export type ConfigSection =
  | 'notification_targets'
  | 'docker_hosts'
  | 'host_aliases'
  | 'alert_rules'
  | 'drop_rules'
  | 'severity_rules'
  | 'saved_views'
  | 'maintenance_schedules'
  | 'api_tokens'
  | 'settings';

export type ConfigPlanItem = Narrow<G.PlanItemResponse, { action: 'add' | 'replace' | 'unchanged' | 'skip' }>;

export type ConfigSectionPreview = Narrow<G.SectionPreview, { name: ConfigSection; items: ConfigPlanItem[] }>;

export type ConfigImportPreview = Narrow<G.ConfigImportPreviewResponse, { sections: ConfigSectionPreview[] }>;

export type ConfigSectionResult = Narrow<G.SectionResult, { name: ConfigSection }>;

/**
 * The whole configuration as a JSON file. With includeSecrets they are encrypted with the password,
 * and the server first checks the admin password.
 */
export async function exportConfiguration(includeSecrets: boolean, password?: string, adminPassword?: string): Promise<Blob> {
  return apiFetchBlob('/api/config/export', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      include_secrets: includeSecrets,
      password: includeSecrets ? password : null,
      admin_password: includeSecrets ? adminPassword : null,
    }),
  });
}

/** What importing the file would do, per section. No password reads the file without its secrets. */
export async function previewConfigurationImport(file: object, password?: string): Promise<ConfigImportPreview> {
  return apiFetch<ConfigImportPreview>('/api/config/import/preview', {
    method: 'POST',
    body: JSON.stringify({ file, password: password || null }),
  });
}

export async function importConfiguration(
  file: object,
  sections: ConfigSection[],
  password?: string,
): Promise<{ sections: ConfigSectionResult[] }> {
  return apiFetch<{ sections: ConfigSectionResult[] }>('/api/config/import', {
    method: 'POST',
    body: JSON.stringify({ file, sections, password: password || null }),
  });
}

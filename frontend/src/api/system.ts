import { apiFetch } from './client.ts';
import { HealthResponse, PrunePreview, PruneResponse, StorageInsights, StorageMetricsResponse, TopSources, VersionInfo } from '../types.ts';

export async function fetchHealth(): Promise<HealthResponse> {
  return apiFetch<HealthResponse>('/api/health');
}

export async function fetchStorageMetrics(): Promise<StorageMetricsResponse> {
  return apiFetch<StorageMetricsResponse>('/api/system/storage');
}

/** The hosts and apps with the most logs in the last 24 hours (worked out by the server every 5 minutes). */
export async function fetchTopSources(): Promise<TopSources> {
  return apiFetch<TopSources>('/api/system/storage/top-sources');
}

/** The Storage page's Insights over every stored day (worked out by the server, reused for up to 5 minutes). */
export async function fetchStorageInsights(): Promise<StorageInsights> {
  return apiFetch<StorageInsights>('/api/system/storage/insights');
}

export async function fetchPrunePreview(retentionDays?: number): Promise<PrunePreview> {
  const query = retentionDays === undefined ? '' : `?retention_days=${retentionDays}`;
  return apiFetch<PrunePreview>(`/api/maintenance/prune/preview${query}`);
}

export async function triggerManualPrune(): Promise<PruneResponse> {
  return apiFetch<PruneResponse>('/api/maintenance/prune', {
    method: 'POST',
  });
}

export async function fetchVersion(refresh: boolean = false): Promise<VersionInfo> {
  const query = refresh ? '?refresh=true' : '';
  return apiFetch<VersionInfo>(`/api/system/version${query}`);
}


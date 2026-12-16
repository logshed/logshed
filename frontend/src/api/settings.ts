import { apiFetch } from './client.ts';
import { SystemSettings } from '../types.ts';
import type * as G from './generated.ts';

/** Sent by the server in place of a stored secret; sending it back unchanged keeps the stored value. */
export const MASKED_SECRET = '********';

export type SettingsResponseData = SystemSettings;

let cachedSettings: SettingsResponseData | null = null;
let settingsPromise: Promise<SettingsResponseData> | null = null;

export function getCachedServerTimezone(): string | undefined {
  return cachedSettings?.server_timezone || undefined;
}

export function getCachedServerTzOffset(): number | undefined {
  return cachedSettings?.server_tz_offset_minutes ?? undefined;
}

export async function fetchSettings(forceRefresh = false): Promise<SettingsResponseData> {
  if (!forceRefresh && cachedSettings) {
    return cachedSettings;
  }
  if (!forceRefresh && settingsPromise) {
    return settingsPromise;
  }
  settingsPromise = apiFetch<SettingsResponseData>('/api/settings').then((data) => {
    cachedSettings = data;
    settingsPromise = null;
    return data;
  }).catch((err) => {
    settingsPromise = null;
    throw err;
  });
  return settingsPromise;
}

export type UpdateSettingsResponse = G.SettingsUpdateResponse;

/** The fields a save sends: those the settings response has, and those only a save carries (the OIDC ones). */
export type SettingsChanges = Partial<SystemSettings> | G.SettingsUpdateRequest;

export async function updateSettings(settings: SettingsChanges): Promise<UpdateSettingsResponse> {
  cachedSettings = null;
  return apiFetch<UpdateSettingsResponse>('/api/settings', {
    method: 'POST',
    body: JSON.stringify(settings),
  });
}

/** Settings > Security's Test button: fetch the provider's discovery document and keys with unsaved values. */
export async function testOidcProvider(values: G.OIDCTestRequest): Promise<G.OIDCTestResponse> {
  return apiFetch<G.OIDCTestResponse>('/api/settings/oidc/test', {
    method: 'POST',
    body: JSON.stringify(values),
  });
}

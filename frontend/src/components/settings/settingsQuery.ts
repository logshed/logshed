import { useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchSettings, SettingsResponseData } from '../../api/settings.ts';
import { fetchVersion } from '../../api/system.ts';
import { VersionInfo } from '../../types.ts';

export const SETTINGS_QUERY_KEY = ['settings'] as const;
export const VERSION_QUERY_KEY = ['version'] as const;

/**
 * The saved system settings, shared by every Settings card. Read from the server each time
 * Settings opens (the cached answer shows meanwhile), so a change made elsewhere since, such as the
 * digest's last run, is never hidden.
 */
export function useSettingsQuery() {
  return useQuery<SettingsResponseData>({
    queryKey: SETTINGS_QUERY_KEY,
    queryFn: () => fetchSettings(true),
  });
}

/** The running version and the latest release, for the About card. A failed check shows nothing. */
export function useVersionQuery() {
  return useQuery<VersionInfo>({
    queryKey: VERSION_QUERY_KEY,
    queryFn: () => fetchVersion(),
  });
}

/** Loads the settings again after a save, resolving once every card has the new values. */
export function useRefreshSettings() {
  const queryClient = useQueryClient();
  return async (): Promise<SettingsResponseData | undefined> => {
    await queryClient.invalidateQueries({ queryKey: SETTINGS_QUERY_KEY });
    return queryClient.getQueryData<SettingsResponseData>(SETTINGS_QUERY_KEY);
  };
}

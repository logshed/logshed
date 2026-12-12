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

export const RELOAD_AFTER_SAVE_FAILED =
  'Saved, but the settings could not be loaded again, so this card may show the old values. Reload the page.';

/**
 * Loads the settings again after a save, resolving once every card has the new values. With
 * `throwOnError`, a failed load rejects (with `RELOAD_AFTER_SAVE_FAILED`), so a card's Save reports
 * it in place of "Saved" over a form refilled from the old values.
 */
export function useRefreshSettings() {
  const queryClient = useQueryClient();
  return async (options: { throwOnError?: boolean } = {}): Promise<SettingsResponseData | undefined> => {
    try {
      await queryClient.invalidateQueries({ queryKey: SETTINGS_QUERY_KEY }, { throwOnError: options.throwOnError });
    } catch {
      throw new Error(RELOAD_AFTER_SAVE_FAILED);
    }
    return queryClient.getQueryData<SettingsResponseData>(SETTINGS_QUERY_KEY);
  };
}

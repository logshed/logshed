import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { updateSettings, UpdateSettingsResponse } from '../../api/settings.ts';
import { SystemSettings } from '../../types.ts';
import { useFlash } from '../../utils/hooks.ts';
import { CardSaveState } from '../common/CardSaveFooter.tsx';

export interface CardSaveOptions {
  /** A message for an invalid value, checked before anything is sent; null when every value is valid. */
  validate?: () => string | null;
  /** Runs after the server accepted the save: reload what it changed. */
  onSaved?: (res: UpdateSettingsResponse) => Promise<unknown> | unknown;
  /** A notice to show beside "Saved" when the save changed something else as well. */
  noticeFor?: (res: UpdateSettingsResponse) => string | null;
  /**
   * What the card kept in this browser (for example "The theme is saved in this browser."): it shows
   * Saved when nothing went to the server, and follows the error when the server's part failed.
   */
  savedInBrowser?: string | null;
}

export interface CardSave extends CardSaveState {
  /**
   * Sends the card's changed fields. Resolves true when they were saved (or there was nothing to
   * save), false on an invalid value or a failed save, so a navigation guard knows whether to go on.
   */
  save: (changes: Partial<SystemSettings>, options?: CardSaveOptions) => Promise<boolean>;
  /** Clears the result shown beside the buttons (Discard). */
  clear: () => void;
}

/** The save of one Settings card: only its own fields, with the result shown at its foot. */
export function useCardSave(failureMessage: string): CardSave {
  const mutation = useMutation({ mutationFn: (changes: Partial<SystemSettings>) => updateSettings(changes) });
  const [saved, flashSaved, setSaved] = useFlash<{ notice: string | null }>(3000);
  const [error, setError] = useState<string | null>(null);

  const save = async (changes: Partial<SystemSettings>, options: CardSaveOptions = {}): Promise<boolean> => {
    if (mutation.isPending) return false;
    setError(null);
    setSaved(null);
    const invalid = options.validate?.() ?? null;
    if (invalid) {
      setError(invalid);
      return false;
    }
    if (Object.keys(changes).length === 0) {
      if (options.savedInBrowser) flashSaved({ notice: null }, 3000);
      return true;
    }
    try {
      const res = await mutation.mutateAsync(changes);
      await options.onSaved?.(res);
      const notice = options.noticeFor?.(res) ?? null;
      flashSaved({ notice }, notice ? 10000 : 3000);
      return true;
    } catch (err: any) {
      const message: string = err?.message || failureMessage;
      // What the browser kept is saved all the same, so the message does not read as if it failed too
      setError(
        options.savedInBrowser ? `${message}${/[.!?]$/.test(message) ? '' : '.'} ${options.savedInBrowser}` : message,
      );
      return false;
    }
  };

  const clear = () => {
    setError(null);
    setSaved(null);
  };

  return { isSaving: mutation.isPending, saved, error, save, clear };
}

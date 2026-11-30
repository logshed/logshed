import React, { useState } from 'react';
import { UnsavedChangesModal } from './UnsavedChangesModal.tsx';

/**
 * Asks before a form dialog closes with changes in it. Give `requestClose` to the dialog's
 * `onClose` (Escape and X) and its Cancel button, and render `prompt` inside the dialog. With
 * nothing changed it closes at once; otherwise Unsaved Changes asks first, and Keep Editing
 * leaves the form as it was. A dialog that stays mounted while closed passes `isOpen`, so a question
 * asked while a save was running is dropped when the save closes the dialog.
 */
export function useUnsavedChangesPrompt(
  isDirty: boolean,
  onClose: () => void,
  isOpen = true,
): { requestClose: () => void; prompt: React.ReactElement } {
  const [asking, setAsking] = useState<boolean>(false);
  if (asking && !isOpen) setAsking(false);

  const requestClose = () => {
    if (asking) return;
    if (isDirty) {
      setAsking(true);
    } else {
      onClose();
    }
  };

  const prompt = (
    <UnsavedChangesModal
      isOpen={asking && isOpen}
      onKeepEditing={() => setAsking(false)}
      onDiscard={() => {
        setAsking(false);
        onClose();
      }}
    />
  );

  return { requestClose, prompt };
}

import { useEffect, useState } from 'react';

/** How long a model may stay silent after it is called before the dialog explains the wait. */
export const THINKING_HINT_DELAY_MS = 5000;

/** The line shown while a called model has sent no text yet. */
export const thinkingHintText = (model: string | undefined) =>
  `Waiting for ${model || 'the model'}: thinking models can take a minute before they write.`;

/**
 * True once `waiting` has stayed true for THINKING_HINT_DELAY_MS. Thinking models (Gemini, for one)
 * stream no text until they finish thinking, which can take a minute, so a silent wait is explained
 * rather than looking stuck.
 */
export function useThinkingHint(waiting: boolean): boolean {
  const [show, setShow] = useState(false);
  useEffect(() => {
    if (!waiting) {
      setShow(false);
      return;
    }
    const timer = setTimeout(() => setShow(true), THINKING_HINT_DELAY_MS);
    return () => clearTimeout(timer);
  }, [waiting]);
  return show;
}

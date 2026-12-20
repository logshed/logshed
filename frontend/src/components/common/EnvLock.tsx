import React from 'react';
import { Lock } from 'lucide-react';

/** The environment variable that sets a setting (GET /api/settings `env_overrides`), or undefined. */
export function lockedBy(
  settings: { env_overrides?: Record<string, string> } | null | undefined,
  key: string,
): string | undefined {
  return settings?.env_overrides?.[key] || undefined;
}

export interface EnvLockProps {
  /** The variable that sets the setting; nothing is shown without one. */
  envVar?: string;
  /** For a control's `aria-describedby`, where the badge is not a Field hint (which links itself). */
  id?: string;
  className?: string;
}

/**
 * The badge under a setting an environment variable sets: the control shows the variable's value
 * and is disabled. A span, so it can sit in a field's hint.
 */
export const EnvLock: React.FC<EnvLockProps> = ({ envVar, id, className }) => {
  if (!envVar) return null;
  return (
    <span
      id={id}
      data-testid="env-lock"
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-warning-500/10 border border-warning-500/20 text-[11px] text-warning-300 ${className ?? ''}`}
    >
      <Lock aria-hidden="true" className="w-3.5 h-3.5 text-warning-400 shrink-0" />
      <span>
        Locked by <span className="font-mono">{envVar}</span>
      </span>
    </span>
  );
};

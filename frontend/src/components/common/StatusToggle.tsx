import React from 'react';
import { Tooltip } from './Tooltip.tsx';

export interface StatusToggleProps extends Omit<React.ComponentPropsWithRef<'button'>, 'children'> {
  enabled: boolean;
  activeLabel?: string;
  inactiveLabel?: string;
  title?: string;
}

/**
 * A clickable status pill that toggles a rule, schedule, or notification target between active and
 * disabled states. `className` is for layout only.
 */
export const StatusToggle: React.FC<StatusToggleProps> = ({
  enabled,
  activeLabel = 'Active',
  inactiveLabel = 'Disabled',
  title,
  type = 'button',
  className,
  ...rest
}) => {
  const look = `inline-flex items-center px-2 py-0.5 rounded text-[10px] font-semibold uppercase tracking-wider border transition cursor-pointer ${
    enabled
      ? 'bg-success-950 text-success-400 border-success-800 hover:bg-success-900/60'
      : 'bg-raised text-fg-muted border-line hover:text-fg-soft'
  }`;

  return (
    <Tooltip content={title ?? (enabled ? 'Click to disable' : 'Click to enable')}>
      <button
        type={type}
        aria-pressed={enabled}
        className={className ? `${look} ${className}` : look}
        {...rest}
      >
        {enabled ? activeLabel : inactiveLabel}
      </button>
    </Tooltip>
  );
};

import React from 'react';
import { Tooltip } from './Tooltip.tsx';

export interface FilterPillProps extends React.ComponentPropsWithRef<'button'> {
  active?: boolean;
  /** 'accent' (border-accent-700, default) or 'strong' (border-accent-500, pinned views). */
  activeTone?: 'accent' | 'strong';
  /** 'chip' (quick filter chip, default) or 'removable' (active filter pill with remove icon). */
  variant?: 'chip' | 'removable';
  mono?: boolean;
  title?: string;
}

/**
 * A compact filter chip in the Console quick-filter strip or the mobile active-filter row.
 * `className` is for layout only.
 */
export const FilterPill: React.FC<FilterPillProps> = ({
  active = false,
  activeTone = 'accent',
  variant = 'chip',
  mono = false,
  type = 'button',
  title,
  disabled,
  className,
  children,
  ...rest
}) => {
  const sizeClass =
    variant === 'removable'
      ? 'inline-flex items-center gap-1 pl-2 pr-1 h-6.5 rounded text-[11px] border shrink-0'
      : 'inline-flex items-center gap-1 px-2 h-6.5 md:h-5.5 rounded text-[11px] border transition shrink-0';

  const stateClass =
    variant === 'removable'
      ? 'bg-accent-950 text-accent-300 border-accent-700 cursor-pointer'
      : active
        ? activeTone === 'strong'
          ? 'bg-accent-950 text-accent-300 border-accent-500 font-semibold cursor-pointer'
          : 'bg-accent-950 text-accent-300 border-accent-700 font-semibold cursor-pointer'
        : disabled
          ? 'bg-raised text-fg-soft border-line opacity-40 cursor-not-allowed'
          : 'bg-raised text-fg-soft border-line hover:border-line-stronger cursor-pointer';

  const full = `${sizeClass} ${mono ? 'font-mono ' : ''}${stateClass}${className ? ` ${className}` : ''}`;

  return (
    <Tooltip content={title}>
      <button
        type={type}
        disabled={disabled}
        className={full}
        {...rest}
      >
        {children}
      </button>
    </Tooltip>
  );
};

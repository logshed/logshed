import React from 'react';
import { Tooltip } from './Tooltip.tsx';

export interface ToggleChipProps extends React.ComponentPropsWithRef<'button'> {
  selected: boolean;
  /** 'filled' (solid accent-700, default) or 'soft' (tinted accent-950 with accent border). */
  look?: 'filled' | 'soft';
  /** 'sm' (compact preset chip, default) or 'md' (larger choice button, e.g. Daily/Weekly/Monthly). */
  size?: 'sm' | 'md';
  mono?: boolean;
  title?: string;
}

/**
 * A selectable option chip for preset lists, severity toggles, and recurrence pickers.
 * `className` is for layout only.
 */
export const ToggleChip: React.FC<ToggleChipProps> = ({
  selected,
  look = 'filled',
  size = 'sm',
  mono = false,
  type = 'button',
  title,
  disabled,
  className,
  children,
  ...rest
}) => {
  const sizeClass =
    size === 'md'
      ? 'px-3 py-2 rounded-lg text-xs font-medium text-center border'
      : 'px-2.5 py-0.5 rounded text-[11px] border';

  const stateClass = disabled
    ? 'opacity-40 cursor-not-allowed bg-canvas text-fg-subtle border-line-subtle'
    : selected
      ? look === 'soft'
        ? 'bg-accent-950 text-accent-300 border-accent-700 cursor-pointer'
        : size === 'md'
          ? 'bg-accent-700 text-on-fill border-accent-500 cursor-pointer'
          : 'bg-accent-700 text-on-fill border-transparent font-semibold shadow-xs cursor-pointer'
      : 'bg-canvas text-fg-muted hover:text-fg hover:bg-raised border-line cursor-pointer';

  const full = `${sizeClass} ${mono ? 'font-mono ' : ''}transition ${stateClass}${className ? ` ${className}` : ''}`;

  return (
    <Tooltip content={title}>
      <button
        type={type}
        disabled={disabled}
        aria-pressed={selected}
        className={full}
        {...rest}
      >
        {children}
      </button>
    </Tooltip>
  );
};

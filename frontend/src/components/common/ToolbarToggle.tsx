import React from 'react';
import { Tooltip } from './Tooltip.tsx';

export type ToolbarToggleTone =
  | 'default'
  | 'surface'
  | 'raised'
  | 'open'
  | 'accent'
  | 'accent-callout'
  | 'accent-surface'
  | 'accent-open'
  | 'success'
  | 'warning';

export type ToolbarToggleDensity = 'compact' | 'compact-icon' | 'bar' | 'inline';

export interface ToolbarToggleProps extends React.ComponentPropsWithRef<'button'> {
  tone?: ToolbarToggleTone;
  density?: ToolbarToggleDensity;
  title?: string;
}

const DENSITIES: Record<ToolbarToggleDensity, string> = {
  compact: 'inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium border transition cursor-pointer',
  'compact-icon': 'inline-flex items-center px-1.5 py-1 rounded text-xs font-medium border transition cursor-pointer',
  bar: 'inline-flex items-center gap-1.5 h-7.5 px-2.5 rounded-sm text-[11px] font-medium border transition cursor-pointer',
  inline: 'inline-flex items-center gap-1 rounded-xs px-1 transition cursor-pointer focus-visible:outline-2 focus-visible:outline-accent-500',
};

const TONES: Record<ToolbarToggleTone, string> = {
  default: 'text-fg-muted border-line hover:text-fg hover:bg-raised',
  surface: 'bg-surface text-fg-soft border-line hover:text-fg-max hover:border-line-stronger',
  raised: 'bg-raised text-fg-soft border-line hover:text-fg-max',
  open: 'bg-raised text-fg-max border-line-strong',
  accent: 'bg-raised text-accent-400 border-accent-800 hover:bg-raised-strong light:hover:text-accent-300',
  'accent-callout': 'bg-accent-950/70 text-accent-300 border-accent-500 hover:bg-accent-950',
  'accent-surface': 'bg-surface text-accent-200 border-accent-500 hover:text-fg-max',
  'accent-open': 'bg-raised text-fg-max border-accent-500',
  success: 'bg-raised text-success-400 border-success-900/60 hover:bg-raised-strong',
  warning: 'bg-warning-950/60 text-warning-300 border-warning-800 hover:bg-warning-900/60',
};

const INLINE_TONES: Partial<Record<ToolbarToggleTone, string>> = {
  default: 'text-fg-muted hover:text-fg',
  accent: 'text-accent-300 hover:text-accent-200',
};

/**
 * A compact toolbar toggle or menu trigger (auto-scroll, volume chart, overflow menu, saved views,
 * search trigger, histogram scale). `className` is for layout only.
 */
export const ToolbarToggle: React.FC<ToolbarToggleProps> = ({
  tone = 'default',
  density = 'compact',
  type = 'button',
  title,
  className,
  children,
  ...rest
}) => {
  const toneClass = density === 'inline' ? (INLINE_TONES[tone] ?? TONES[tone]) : TONES[tone];
  const full = `${DENSITIES[density]} ${toneClass}${className ? ` ${className}` : ''}`;

  return (
    <Tooltip content={title}>
      <button
        type={type}
        className={full}
        {...rest}
      >
        {children}
      </button>
    </Tooltip>
  );
};

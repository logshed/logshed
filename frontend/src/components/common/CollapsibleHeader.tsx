import React from 'react';

export interface CollapsibleHeaderProps extends React.ComponentPropsWithRef<'button'> {
  open: boolean;
  /** Surface background: 'surface' (default), 'canvas', or 'transparent'. */
  tone?: 'surface' | 'canvas' | 'transparent';
}

const TONES = {
  surface: 'p-3 bg-surface hover:bg-surface-hover',
  canvas: 'p-3 bg-canvas hover:bg-surface/60',
  transparent: 'p-2.5 flex-wrap gap-2 hover:bg-raised/60 select-none',
};

/**
 * A full-width clickable header that expands and collapses a section below it (model chain,
 * follow-up thread, prompt details, setup snippet). `aria-expanded` follows `open`.
 */
export const CollapsibleHeader: React.FC<CollapsibleHeaderProps> = ({
  open,
  tone = 'surface',
  type = 'button',
  className,
  children,
  ...rest
}) => {
  const look = `w-full flex items-center justify-between transition text-left cursor-pointer ${TONES[tone]}`;
  return (
    <button
      type={type}
      aria-expanded={open}
      className={className ? `${look} ${className}` : look}
      {...rest}
    >
      {children}
    </button>
  );
};

import React from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Tooltip } from './Tooltip.tsx';

/**
 * The app's buttons. Each variant has one look everywhere; `className` is for layout only (width,
 * margins, flex placement), never colour, padding, font or corners.
 *
 * - primary: the main action of a card or dialog (white on accent-700, 5.9:1).
 * - secondary: other actions, and Cancel.
 * - danger: an action that deletes or revokes something.
 * - danger-soft: a red-tinted action that throws work away but is not the main one (Discard Changes).
 * - warning: a prominent caution action (dark text on warning-500).
 * - warning-soft: a muted amber-tinted action (Reset active filters, extend a maintenance window).
 * - soft: an accent-tinted action that sits beside content rather than ending a form (install a preset,
 *   save the current view).
 * - ghost: a quiet action in a toolbar or row, with no fill until hovered.
 * - link: an inline text-link action with no box or padding.
 *
 * Every boxed variant has a 1 px border (transparent where it shows none), so buttons of different
 * variants side by side are the same height.
 */
export type ButtonVariant =
  | 'primary'
  | 'secondary'
  | 'danger'
  | 'danger-soft'
  | 'warning'
  | 'warning-soft'
  | 'soft'
  | 'ghost'
  | 'link';
export type ButtonSize = 'xs' | 'sm' | 'md' | 'lg';
export type LinkTone = 'accent' | 'muted' | 'warning' | 'danger' | 'inherit';

// No white-space here: a class added after the look cannot override one in it (Tailwind orders
// utilities by stylesheet, not by class order), so each button chooses nowrap or wrapping itself.
const BASE =
  'inline-flex items-center justify-center gap-1.5 rounded-sm border font-medium transition cursor-pointer select-none disabled:opacity-50 disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:cursor-not-allowed';

const LINK_BASE =
  'inline-flex items-center gap-1 rounded-xs font-medium transition cursor-pointer select-none disabled:opacity-50 disabled:cursor-not-allowed aria-disabled:opacity-50 aria-disabled:cursor-not-allowed focus-visible:outline-2 focus-visible:outline-accent-500';

const VARIANTS: Record<Exclude<ButtonVariant, 'link'>, string> = {
  primary: 'border-transparent bg-accent-700 hover:bg-accent-600 text-on-fill shadow-xs',
  secondary: 'border-line bg-raised hover:bg-raised-hover text-fg-soft hover:text-fg-max',
  danger: 'border-transparent bg-danger-600 hover:bg-danger-500 text-on-fill shadow-xs',
  'danger-soft': 'border-danger-800/60 bg-danger-950/40 hover:bg-danger-900/40 text-danger-400 hover:text-danger-300',
  warning: 'border-transparent bg-warning-500 hover:bg-warning-fill-hover text-on-warning shadow-xs',
  'warning-soft': 'border-warning-600/70 bg-warning-950/70 hover:bg-warning-900/90 text-warning-300',
  soft: 'border-accent-500/30 bg-accent-500/10 hover:bg-accent-500/20 text-accent-400',
  ghost: 'border-transparent text-fg-muted hover:text-fg hover:bg-raised',
};

const LINK_TONES: Record<LinkTone, string> = {
  accent: 'text-accent-400 hover:text-accent-300',
  muted: 'text-fg-muted hover:text-fg',
  warning: 'text-warning-400 hover:text-warning-300',
  danger: 'text-danger-400 hover:text-danger-300',
  inherit: 'hover:text-fg-max',
};

// Below md, a small button is at least 32 px tall, as icon buttons are, so it is easy to tap.
// xs stays compact at every width (e.g. a Reset button inside a 26 px filter-pill strip).
const SIZES: Record<ButtonSize, string> = {
  xs: 'px-2 py-0.5 text-xs',
  sm: 'px-2.5 py-1 text-[11px] max-md:min-h-8',
  md: 'px-3.5 py-1.5 text-xs',
  lg: 'px-4 py-2.5 text-sm',
};

const LINK_SIZES: Record<ButtonSize, string> = {
  xs: 'text-[10px]',
  sm: 'text-[11px]',
  md: 'text-xs',
  lg: 'text-sm',
};

/** The classes of a button's look, for the few links and labels that must look like a button. */
export function buttonClass(
  variant: ButtonVariant = 'secondary',
  size: ButtonSize = 'md',
  wrap = false,
  linkTone: LinkTone = 'accent',
  underline = true,
): string {
  if (variant === 'link') {
    return `${LINK_BASE}${underline ? ' underline' : ''} ${LINK_TONES[linkTone]} ${LINK_SIZES[size]}`;
  }
  return `${BASE} ${wrap ? 'whitespace-normal' : 'whitespace-nowrap'} ${VARIANTS[variant]} ${SIZES[size]}`;
}

export interface ButtonProps extends React.ComponentPropsWithRef<'button'> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Colour tone for `variant="link"` (defaults to `accent`). */
  linkTone?: LinkTone;
  /** Underline for `variant="link"` (defaults to `true`). */
  underline?: boolean;
  /** An icon before the label. */
  icon?: React.ReactNode;
  /** Lets a long label wrap onto more lines instead of staying on one. */
  wrap?: boolean;
  /** Shown in LogShed's tooltip (not the browser's), and read as the button's description. */
  title?: string;
}

export const Button: React.FC<ButtonProps> = ({
  variant = 'secondary',
  size = 'md',
  linkTone = 'accent',
  underline = true,
  icon,
  wrap = false,
  type = 'button',
  title,
  className,
  children,
  ...rest
}) => {
  const look = buttonClass(variant, size, wrap, linkTone, underline);
  return (
    <Tooltip content={title}>
      <button
        type={type}
        className={className ? `${look} ${className}` : look}
        {...rest}
      >
        {icon}
        {children}
      </button>
    </Tooltip>
  );
};

export interface RowButtonProps extends React.ComponentPropsWithRef<'button'> {
  /** Shown in LogShed's tooltip (not the browser's), and read as the button's description. */
  title?: string;
}

/**
 * A row's own content made clickable (a pattern's template that opens its logs): it fills its
 * cell, keeps the text's look and alignment, and shows the accent colour on hover and a focus ring.
 * `className` is for layout only.
 */
export const RowButton: React.FC<RowButtonProps> = ({ type = 'button', title, className, children, ...rest }) => (
  <Tooltip content={title}>
    <button
      type={type}
      className={`block w-full text-left rounded-sm cursor-pointer transition-colors hover:text-accent-300 focus-visible:outline-2 focus-visible:outline-accent-500${className ? ` ${className}` : ''}`}
      {...rest}
    >
      {children}
    </button>
  </Tooltip>
);

export type IconButtonVariant = 'ghost' | 'secondary' | 'danger';

const ICON_VARIANTS: Record<IconButtonVariant, string> = {
  ghost: 'border-transparent text-fg-muted hover:text-fg hover:bg-raised',
  secondary: 'border-line bg-raised hover:bg-raised-hover text-fg-muted hover:text-fg-max',
  // A quiet delete or remove: grey until hovered
  danger: 'border-transparent text-fg-muted hover:text-danger-400 hover:bg-raised',
};

// Below md (where the tables become cards), every sm/md icon button is at least 32 px square, so it
// is easy to tap. xs stays compact at every width (tiny icons inside chips, callouts, or reorder rows).
const ICON_SIZES: Record<ButtonSize, string> = {
  xs: 'p-0.5',
  sm: 'p-1 max-md:min-w-8 max-md:min-h-8',
  md: 'p-1.5 max-md:min-w-8 max-md:min-h-8',
  lg: 'p-2',
};

export interface IconButtonProps extends Omit<React.ComponentPropsWithRef<'button'>, 'aria-label'> {
  /** The button's name for screen readers, and its tooltip unless `title` is given. */
  label: string;
  /** A tooltip that says more than `label` (LogShed's tooltip, not the browser's). */
  title?: string;
  variant?: IconButtonVariant;
  size?: ButtonSize;
  children: React.ReactNode;
}

/** A button that shows only an icon. It always has a name. */
export const IconButton: React.FC<IconButtonProps> = ({
  label,
  variant = 'ghost',
  size = 'md',
  type = 'button',
  title,
  className,
  children,
  ...rest
}) => {
  const look = `inline-flex items-center justify-center shrink-0 rounded-sm border transition cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${ICON_VARIANTS[variant]} ${ICON_SIZES[size]}`;
  return (
    <Tooltip content={title ?? label}>
      <button
        type={type}
        aria-label={label}
        className={className ? `${look} ${className}` : look}
        {...rest}
      >
        {children}
      </button>
    </Tooltip>
  );
};

export interface DisclosureButtonProps extends Omit<React.ComponentPropsWithRef<'button'>, 'aria-expanded' | 'onClick'> {
  open: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}

/**
 * A row that opens and closes the part under it (an object in the log drawer's JSON tree): a chevron,
 * then its content, left-aligned and wrapping. `aria-expanded` follows `open`.
 */
export const DisclosureButton: React.FC<DisclosureButtonProps> = ({
  open,
  onToggle,
  type = 'button',
  className,
  children,
  ...rest
}) => {
  const look =
    'flex min-w-0 items-start gap-1 rounded-sm py-0.5 text-left hover:bg-raised cursor-pointer touch-manipulation';
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <button
      type={type}
      aria-expanded={open}
      onClick={onToggle}
      className={className ? `${look} ${className}` : look}
      {...rest}
    >
      <Chevron className="mt-0.5 h-4 w-4 shrink-0 text-fg-muted" aria-hidden="true" />
      {children}
    </button>
  );
};

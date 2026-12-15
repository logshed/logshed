import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

/**
 * LogShed's own tooltip, in place of the browser's `title` (which appears late, looks unlike the
 * app, and never shows on a phone or to keyboard users).
 *
 * - Shows at once when a mouse or pen points at the element, and when the element gets focus from
 *   Tab or Shift+Tab (not when a dialog or script moves focus, or a click gives it).
 * - Esc, a press anywhere (on the element too, so a drag or a click never carries it along) or
 *   leaving the element hides it. Esc is not taken from anything else: one Esc hides the tooltip and
 *   also closes the dialog or dropdown it is in, as it did with the browser's title.
 * - On a touch screen, a tap on a control runs the control and shows nothing; a tap on an element
 *   that does nothing else (`tapToOpen`, on by default for a non-control) opens it, and a tap
 *   anywhere closes it.
 * - The box sits above the element, or below when there is no room above, and stays 8 px inside the
 *   viewport. It never covers the element it describes.
 * - Screen readers hear the text as the element's description (`aria-describedby`, pointing at a
 *   hidden copy that is always there), unless it is the element's name already (`aria-label`). The
 *   box itself is hidden from them, so it is not read twice. A control that renders no text and has
 *   no name of its own is named by the tooltip, as the browser named it by its title.
 */

const VIEWPORT_MARGIN = 8;
const GAP = 6;

// Whether the last focus came from the keyboard's Tab. A focus that follows a Tab keydown shows the
// tooltip; a focus moved by a dialog opening, or given by a click, does not.
let lastInputWasTab = false;
let listening = false;
function trackInput(): void {
  if (listening || typeof document === 'undefined') return;
  listening = true;
  document.addEventListener('keydown', (e) => { lastInputWasTab = e.key === 'Tab'; }, true);
  document.addEventListener('pointerdown', () => { lastInputWasTab = false; }, true);
}

/** True while the focus that just happened came from Tab or Shift+Tab. */
export function focusCameFromTab(): boolean {
  trackInput();
  return lastInputWasTab;
}

export interface TooltipPosition {
  top: number;
  left: number;
  placement: 'top' | 'bottom';
}

/** Where a box of `box` size goes for a trigger at `anchor`, inside a `viewport` of that size. */
export function placeTooltip(
  anchor: { top: number; bottom: number; left: number; width: number },
  box: { width: number; height: number },
  viewport: { width: number; height: number },
): TooltipPosition {
  const roomAbove = anchor.top - GAP - VIEWPORT_MARGIN;
  const roomBelow = viewport.height - anchor.bottom - GAP - VIEWPORT_MARGIN;
  const placement = box.height <= roomAbove || roomAbove >= roomBelow ? 'top' : 'bottom';
  const top = placement === 'top' ? anchor.top - GAP - box.height : anchor.bottom + GAP;
  const middle = anchor.left + anchor.width / 2 - box.width / 2;
  const maxLeft = viewport.width - VIEWPORT_MARGIN - box.width;
  const left = Math.max(VIEWPORT_MARGIN, Math.min(middle, maxLeft));
  return { top: Math.max(VIEWPORT_MARGIN, top), left, placement };
}

interface TooltipBoxProps {
  anchor: HTMLElement;
  id?: string;
  wide?: boolean;
  children: React.ReactNode;
}

/** The floating box, fixed to the viewport beside `anchor`. Shared by Tooltip and HelpTip. */
export const TooltipBox: React.FC<TooltipBoxProps> = ({ anchor, id, wide = false, children }) => {
  const boxRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<TooltipPosition | null>(null);

  const place = useCallback(() => {
    const box = boxRef.current;
    if (!box) return;
    const a = anchor.getBoundingClientRect();
    const b = box.getBoundingClientRect();
    setPos(placeTooltip(
      { top: a.top, bottom: a.bottom, left: a.left, width: a.width },
      { width: b.width, height: b.height },
      { width: window.innerWidth, height: window.innerHeight },
    ));
  }, [anchor]);

  useLayoutEffect(place, [place, children]);
  useEffect(() => {
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [place]);

  return createPortal(
    <div
      ref={boxRef}
      id={id}
      aria-hidden="true"
      data-testid="tooltip"
      data-placement={pos?.placement}
      style={{ top: pos?.top ?? 0, left: pos?.left ?? 0, visibility: pos ? 'visible' : 'hidden' }}
      className={`fixed z-10000 pointer-events-none ${wide ? 'max-w-80' : 'max-w-64'} w-max rounded-md border border-line-strong bg-raised-max light:bg-surface px-2.5 py-1.5 text-[11px] leading-snug text-fg-strong shadow-lg whitespace-pre-line break-words`}
    >
      {children}
    </div>,
    document.body,
  );
};

type Handlers = {
  onPointerEnter?: (e: React.PointerEvent<HTMLElement>) => void;
  onPointerLeave?: (e: React.PointerEvent<HTMLElement>) => void;
  onPointerDown?: (e: React.PointerEvent<HTMLElement>) => void;
  onPointerUp?: (e: React.PointerEvent<HTMLElement>) => void;
  onFocus?: (e: React.FocusEvent<HTMLElement>) => void;
  onBlur?: (e: React.FocusEvent<HTMLElement>) => void;
};

type TriggerProps = Handlers & {
  'aria-label'?: string;
  'aria-labelledby'?: string;
  'aria-describedby'?: string;
  role?: string;
  onClick?: unknown;
  ref?: React.Ref<HTMLElement>;
};

function setRef<T>(ref: React.Ref<T> | undefined, value: T | null): void {
  if (typeof ref === 'function') ref(value);
  else if (ref) (ref as React.RefObject<T | null>).current = value;
}

const CONTROL_TAGS = new Set(['button', 'a', 'input', 'select', 'textarea', 'label', 'summary']);

export interface TooltipProps {
  /** The text. Nothing is shown, and the child is returned as it is, when empty. */
  content: React.ReactNode;
  /** One element that takes a ref and the pointer and focus handlers (a DOM element or a component that passes them on). */
  children: React.ReactElement;
  /**
   * Opens on a tap on a touch screen. On by default for an element that is not a control (no
   * `onClick`, not a button, link or field), off for one that is, since its tap runs the control.
   */
  tapToOpen?: boolean;
  /** Up to 20rem wide instead of 16rem, for a paragraph. */
  wide?: boolean;
}

export const Tooltip: React.FC<TooltipProps> = ({ content, children, tapToOpen, wide = false }) => {
  const id = useId();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [open, setOpen] = useState(false);
  const [element, setElement] = useState<HTMLElement | null>(null);
  // Whether the rendered element has no name and no text, so the tooltip must name it. Read from the
  // page after each render, because text drawn by a component inside the element is not in its props.
  const [nameless, setNameless] = useState(false);
  trackInput();

  const child = children as React.ReactElement<TriggerProps>;
  const props = child.props;
  const isControl = (typeof child.type === 'string' && CONTROL_TAGS.has(child.type)) || props.onClick !== undefined;
  const tapOpens = tapToOpen ?? !isControl;
  const text = typeof content === 'string' ? content : null;
  const namesIt = text !== null && (isControl || props.role === 'button') && !props['aria-label'] && !props['aria-labelledby'] && nameless;
  const describes = !namesIt && (text === null || text !== props['aria-label']);

  const childRef = props.ref;
  const refCallback = useCallback(
    (el: HTMLElement | null) => {
      setElement(el);
      setRef(childRef, el);
    },
    [childRef],
  );

  useLayoutEffect(() => {
    if (!element) return;
    const own = element.getAttribute('aria-label') !== null && !namesIt;
    const next = !own && !element.getAttribute('aria-labelledby') && !(element.textContent ?? '').trim();
    if (next !== nameless) setNameless(next);
    // The child is new on each render of the parent, which is when the element's text can change
  }, [element, namesIt, nameless, child]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    const onPress = (e: PointerEvent) => {
      if (anchor && e.target instanceof Node && anchor.contains(e.target)) return;
      setOpen(false);
    };
    // On window, in the capture phase, where the dropdowns listen: they stop Esc from going further
    window.addEventListener('keydown', onKey, true);
    document.addEventListener('pointerdown', onPress, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      document.removeEventListener('pointerdown', onPress, true);
    };
  }, [open, anchor]);

  if (content === null || content === undefined || content === '' || content === false) return children;

  const show = (el: HTMLElement) => {
    setAnchor(el);
    setOpen(true);
  };

  const handlers: Handlers = {
    onPointerEnter: (e) => {
      props.onPointerEnter?.(e);
      if (e.pointerType !== 'touch') show(e.currentTarget);
    },
    onPointerLeave: (e) => {
      props.onPointerLeave?.(e);
      if (e.pointerType !== 'touch') setOpen(false);
    },
    onPointerDown: (e) => {
      props.onPointerDown?.(e);
      // A press is the user acting on the element (a click, a drag): the tooltip would cover the result
      if (e.pointerType !== 'touch') setOpen(false);
    },
    onPointerUp: (e) => {
      props.onPointerUp?.(e);
      if (e.pointerType === 'touch' && tapOpens) {
        if (!open) setAnchor(e.currentTarget);
        setOpen(!open);
      }
    },
    onFocus: (e) => {
      props.onFocus?.(e);
      if (lastInputWasTab) show(e.currentTarget);
    },
    onBlur: (e) => {
      props.onBlur?.(e);
      setOpen(false);
    },
  };

  const describedBy = describes ? [props['aria-describedby'], id].filter(Boolean).join(' ') : props['aria-describedby'];
  // On the element itself, never a wrapper, so the element keeps its identity (and focus) when it
  // becomes disabled. Current browsers send pointerenter and pointerleave to a disabled button.
  const trigger = React.cloneElement(child, {
    ...handlers,
    ref: refCallback,
    'aria-describedby': describedBy,
    ...(namesIt ? { 'aria-label': text } : {}),
  });

  return (
    <>
      {trigger}
      {describes && createPortal(<span id={id} hidden data-tooltip-text>{content}</span>, document.body)}
      {open && anchor && (
        <TooltipBox anchor={anchor} wide={wide}>
          {content}
        </TooltipBox>
      )}
    </>
  );
};

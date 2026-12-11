import React, { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { CircleHelp } from 'lucide-react';
import { TooltipBox, focusCameFromTab } from './Tooltip.tsx';

/** The text in a label or title, for naming its help ("Host Alias *" gives "Host Alias"). */
export function plainText(node: React.ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(plainText).join('');
  if (React.isValidElement<{ children?: React.ReactNode }>(node)) return plainText(node.props.children);
  return '';
}

/** The topic for a label's help: its text without a required mark, or a general word without text. */
export function helpTopic(label: React.ReactNode, fallback: string): string {
  const text = plainText(label).replace(/\*/g, '').replace(/\s+/g, ' ').trim();
  return text || fallback;
}

export interface HelpTipProps {
  /** What the help is about, for the button's name: "About Syslog Host Aliases". */
  topic: string;
  /** The help: a sentence or a few short paragraphs. */
  children: React.ReactNode;
}

/**
 * A `?` button beside a heading that opens how-it-works detail in the tooltip's box, so the card
 * opens on its controls. Pointing with a mouse or reaching it with Tab shows it, and moving away
 * hides it, click or not. A tap or Enter (no hover there) keeps it open until Esc, a press
 * anywhere else, leaving it, or a second tap or Enter. Screen
 * readers hear the help as the button's description.
 */
export const HelpTip: React.FC<HelpTipProps> = ({ topic, children }) => {
  const id = useId();
  const [button, setButton] = useState<HTMLButtonElement | null>(null);
  const [hovered, setHovered] = useState(false);
  const [pinned, setPinned] = useState(false);
  const open = hovered || pinned;
  // How the last press began: a mouse click does not pin the help (pointing already shows it)
  const pressType = useRef<string>('');

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      // Help opened on purpose (a tap or Enter) takes the first Esc, so a dialog around it stays
      // open; help shown by pointing or Tab lets the same Esc close the dialog too, as a tooltip does
      if (pinned) {
        e.stopPropagation();
        e.preventDefault();
      }
      setPinned(false);
      setHovered(false);
    };
    const onPress = (e: PointerEvent) => {
      if (button && e.target instanceof Node && button.contains(e.target)) return;
      setPinned(false);
      setHovered(false);
    };
    window.addEventListener('keydown', onKey, true);
    // When pinned (tap or Enter), a transparent backdrop absorbs the dismissing click so it does
    // not click through to rows or buttons underneath; when hovered only, pointerdown dismisses.
    if (!pinned) document.addEventListener('pointerdown', onPress, true);
    return () => {
      window.removeEventListener('keydown', onKey, true);
      if (!pinned) document.removeEventListener('pointerdown', onPress, true);
    };
  }, [open, pinned, button]);

  return (
    <>
      <button
        ref={setButton}
        type="button"
        aria-label={`About ${topic}`}
        aria-describedby={id}
        data-open={open || undefined}
        onPointerDown={(e) => { pressType.current = e.pointerType; }}
        onClick={(e) => {
          // detail is 0 for Enter or Space on the button
          const fromMouse = e.detail > 0 && pressType.current !== 'touch' && pressType.current !== '';
          pressType.current = '';
          if (fromMouse) return;
          if (pinned) {
            setPinned(false);
            setHovered(false);
          } else {
            setPinned(true);
          }
        }}
        onPointerEnter={(e) => { if (e.pointerType !== 'touch') setHovered(true); }}
        onPointerLeave={(e) => { if (e.pointerType !== 'touch') setHovered(false); }}
        onFocus={() => { if (focusCameFromTab()) setHovered(true); }}
        onBlur={() => { setPinned(false); setHovered(false); }}
        // An invisible layer makes the 14 px icon a 32 by 24 px tap target without moving the heading;
        // 5 px above and below stays inside a label's row, clear of the field under it
        className="relative inline-flex shrink-0 items-center justify-center rounded-full text-fg-muted hover:text-accent-400 data-open:text-accent-400 cursor-pointer normal-case tracking-normal before:absolute before:-inset-x-[9px] before:-inset-y-[5px] before:content-['']"
      >
        <CircleHelp className="w-3.5 h-3.5" aria-hidden="true" />
      </button>
      {createPortal(<span id={id} hidden data-tooltip-text>{children}</span>, document.body)}
      {pinned && createPortal(
        <div
          aria-hidden="true"
          data-testid="helptip-backdrop"
          data-no-pull-refresh
          className="fixed inset-0 z-9999 bg-transparent"
          onClick={(e) => {
            e.stopPropagation();
            setPinned(false);
            setHovered(false);
          }}
        />,
        document.body,
      )}
      {open && button && (
        <TooltipBox anchor={button} wide>
          {children}
        </TooltipBox>
      )}
    </>
  );
};

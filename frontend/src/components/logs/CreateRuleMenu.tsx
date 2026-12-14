import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { ChevronDown, ListPlus } from 'lucide-react';
import { Button } from '../common/Button.tsx';
import { MenuItem } from '../common/MenuItem.tsx';

export interface CreateRuleOption {
  key: string;
  label: string;
  description: string;
  icon: React.ReactNode;
  onSelect: () => void;
}

/**
 * The log drawer's Create Rule from Log button: a menu of the rule types the drawer offers, each
 * with a one-line description. Arrow keys move between them; Escape, Tab or a click outside close
 * it and return focus to the button.
 */
export const CreateRuleMenu: React.FC<{ options: CreateRuleOption[] }> = ({ options }) => {
  const [open, setOpen] = useState(false);
  // Opens under the button, from its left edge, or from its right edge where that would run off screen
  const [alignRight, setAlignRight] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) buttonRef.current?.focus();
  };

  useLayoutEffect(() => {
    if (!open || !buttonRef.current || !menuRef.current) return;
    const button = buttonRef.current.getBoundingClientRect();
    setAlignRight(button.left + menuRef.current.offsetWidth > window.innerWidth - 8);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
    // Escape closes the menu, not the drawer under it (the dialog stack listens after the capture phase)
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      buttonRef.current?.focus();
    };
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node;
      if (menuRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setOpen(false);
    };
    window.addEventListener('keydown', onKeyDown, true);
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown, true);
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [open]);

  const handleMenuKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      close(true);
      return;
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') return;
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
    if (items.length === 0) return;
    // Stops the drawer's arrow keys, which step to the newer or older log
    e.preventDefault();
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      e.key === 'Home' ? 0
        : e.key === 'End' ? items.length - 1
          : e.key === 'ArrowDown' ? (current + 1) % items.length
            : (current - 1 + items.length) % items.length;
    items[next].focus();
  };

  return (
    <div className="relative">
      <Button
        ref={buttonRef}
        variant="secondary"
        className="w-full"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        title="Create a drop, alert or severity rule from this log"
        icon={<ListPlus className="w-3.5 h-3.5 shrink-0 text-accent-400" />}
      >
        {/* Phones give the button half the drawer: the short label, and no arrow */}
        <span>Create Rule{' '}<span className="hidden sm:inline">from Log</span></span>
        <ChevronDown className="hidden sm:block w-3.5 h-3.5 shrink-0 text-fg-muted" aria-hidden="true" />
      </Button>
      {open && (
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          aria-label="Create a rule from this log"
          data-testid="create-rule-menu"
          onKeyDown={handleMenuKeyDown}
          className={`absolute ${alignRight ? 'right-0' : 'left-0'} top-full mt-1 z-30 w-72 max-w-[calc(100vw-2rem)] rounded-md border border-line bg-surface shadow-xl py-1 text-xs font-sans`}
        >
          {options.map((opt) => (
            <MenuItem
              key={opt.key}
              className="items-start"
              icon={<span className="mt-0.5 shrink-0" aria-hidden="true">{opt.icon}</span>}
              onClick={() => {
                // Focus goes back to the button first, so the dialog the option opens returns it there
                close(true);
                opt.onSelect();
              }}
            >
              <span className="flex flex-col gap-0.5 min-w-0">
                <span className="text-fg font-medium">{opt.label}</span>
                <span className="text-[11px] text-fg-muted leading-snug">{opt.description}</span>
              </span>
            </MenuItem>
          ))}
        </div>
      )}
    </div>
  );
};

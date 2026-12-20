import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Download, MoreHorizontal, Plus, RefreshCw, RotateCcw, Upload, Zap } from 'lucide-react';
import { useMediaQuery } from '../../utils/hooks.ts';
import { Button, IconButton } from '../common/Button.tsx';
import { ConfirmDialog } from '../common/ConfirmDialog.tsx';
import { HelpTip } from '../common/HelpTip.tsx';
import { MenuItem } from '../common/MenuItem.tsx';

export interface RuleCardHeaderCounter {
  /** Total count shown in the header pill when above 0. */
  total: number;
  /** Short word beside the count (for example "dropped" or "changed"). */
  label: string;
}

export interface RuleCardHeaderReset {
  /** Singular noun for the rule type ("alert rule", "drop rule", "severity rule"). */
  ruleNoun: string;
  /** How many rules currently have a count above 0. */
  ruleCount: number;
  /** Sum of counts across all rules. */
  total: number;
  /** Singular/plural phrase in the confirmation dialog (for example ["dropped log", "dropped logs"]). */
  unit: [singular: string, plural: string];
  /** Short singular/plural word in the menu subtitle (for example ["dropped", "dropped"], ["firing", "firings"]). */
  subtitleUnit: [singular: string, plural: string];
  /** Second sentence in the confirmation dialog saying what stays as it is. */
  keeps: string;
  onReset: () => Promise<void>;
}

export interface RuleCardHeaderPresets {
  onOpen: () => void;
  /** Tooltip on the desktop Presets button. */
  title: string;
  /** Subtitle under "Browse Presets" in the mobile overflow menu. */
  menuSubtitle: string;
}

export interface RuleCardHeaderRefresh {
  onRefresh: () => void;
  isLoading: boolean;
}

export interface RuleCardHeaderProps {
  title: string;
  icon: React.ReactElement<{ className?: string }>;
  help: React.ReactNode;
  /** Total counter pill shown on Drop and Severity Rules (omitted on Alert Rules). */
  counter?: RuleCardHeaderCounter;
  /** Refresh action shown on Drop and Severity Rules (omitted on Alert Rules). */
  refresh?: RuleCardHeaderRefresh;
  /** Presets action shown on Alert and Drop Rules (omitted on Severity Rules). */
  presets?: RuleCardHeaderPresets;
  onExportAll: () => void;
  onFileImport: (e: React.ChangeEvent<HTMLInputElement>) => void;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
  resetCounters: RuleCardHeaderReset;
  onCreateNew: () => void;
  createTitle?: string;
}

function counted(n: number, singular: string, plural: string): string {
  return `${n.toLocaleString()} ${n === 1 ? singular : plural}`;
}

/**
 * Responsive card header shared by Alert Rules, Drop Rules and Severity Rules.
 *
 * Below 768 px (`md`), keeps a single row with the title (and counter pill stacked under it when
 * above 0) on the left and `[...]` + `[+ New Rule]` on the right; Presets, Refresh counts, Export,
 * Import and Reset all counters live in the overflow menu. From 768 px up, the counter pill and a
 * quiet ghost Refresh button sit inline beside the title, Presets stays one click beside `[...]`
 * and `[+ New Rule]`, and the overflow menu holds Export, Import and Reset all counters.
 */
export const RuleCardHeader: React.FC<RuleCardHeaderProps> = ({
  title,
  icon,
  help,
  counter,
  refresh,
  presets,
  onExportAll,
  onFileImport,
  fileInputRef,
  resetCounters,
  onCreateNew,
  createTitle,
}) => {
  const isMobile = useMediaQuery('(max-width: 767px)');
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuPos, setMenuPos] = useState<{ top: number; right: number } | null>(null);
  const [resetDialogOpen, setResetDialogOpen] = useState(false);
  const [isResetting, setIsResetting] = useState(false);

  const actionsRef = useRef<HTMLDivElement>(null);
  const overflowBtnRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const openFocusTargetRef = useRef<'first' | 'last'>('first');
  const menuId = useId();

  const closeMenu = (refocus: boolean) => {
    setMenuOpen(false);
    if (refocus) overflowBtnRef.current?.focus();
  };

  const menuMounted = menuOpen && menuPos !== null;

  // Close the menu when crossing the 768 px breakpoint so mobile-only items unmounting cannot orphan focus
  useEffect(() => {
    if (!menuOpen) return;
    const active = document.activeElement;
    const focusLostOrInside =
      !active || active === document.body || Boolean(menuRef.current?.contains(active));
    setMenuOpen(false);
    if (focusLostOrInside) overflowBtnRef.current?.focus();
    // Only react to breakpoint changes, not to menuOpen toggling
    // eslint-disable-next-line react-hooks/exhaustive-deps -- close only when crossing the mobile/desktop breakpoint
  }, [isMobile]);

  useLayoutEffect(() => {
    if (!menuOpen) {
      setMenuPos(null);
      return;
    }
    const updatePosition = () => {
      const btn = overflowBtnRef.current;
      if (!btn) return;
      const btnRect = btn.getBoundingClientRect();
      const anchorRight = isMobile && actionsRef.current
        ? actionsRef.current.getBoundingClientRect().right
        : btnRect.right;
      const menuWidth = menuRef.current?.offsetWidth ?? 240;
      const menuHeight = menuRef.current?.offsetHeight ?? 0;

      const idealRight = Math.max(8, window.innerWidth - anchorRight);
      const maxRight = Math.max(8, window.innerWidth - menuWidth - 8);
      const nextRight = Math.min(idealRight, maxRight);

      let nextTop = btnRect.bottom + 6;
      if (menuHeight > 0 && nextTop + menuHeight > window.innerHeight - 8) {
        if (btnRect.top - 6 - menuHeight >= 8) {
          nextTop = btnRect.top - menuHeight - 6;
        } else {
          nextTop = Math.max(8, Math.min(nextTop, window.innerHeight - menuHeight - 8));
        }
      }

      setMenuPos((prev) =>
        prev && prev.top === nextTop && prev.right === nextRight
          ? prev
          : { top: nextTop, right: nextRight }
      );
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [menuOpen, isMobile, menuMounted]);

  useEffect(() => {
    if (!menuMounted) return;
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not([disabled])') ?? []
    );
    if (items.length === 0) return;
    const target = openFocusTargetRef.current === 'last' ? items[items.length - 1] : items[0];
    openFocusTargetRef.current = 'first';
    target.focus();
  }, [menuMounted]);

  useEffect(() => {
    if (!menuOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      e.stopPropagation();
      setMenuOpen(false);
      overflowBtnRef.current?.focus();
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => {
      window.removeEventListener('keydown', onKeyDown, true);
    };
  }, [menuOpen]);

  const handleMenuKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      closeMenu(true);
      return;
    }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') return;
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not([disabled])') ?? []
    );
    if (items.length === 0) return;
    e.preventDefault();
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      e.key === 'Home' ? 0
        : e.key === 'End' ? items.length - 1
          : e.key === 'ArrowDown' ? (current + 1) % items.length
            : (current - 1 + items.length) % items.length;
    items[next].focus();
  };

  const handleConfirmReset = async () => {
    setIsResetting(true);
    try {
      await resetCounters.onReset();
    } finally {
      setIsResetting(false);
      setResetDialogOpen(false);
    }
  };

  const resetSubtitle =
    resetCounters.total === 0
      ? 'Every counter is already 0'
      : `Clears ${counted(resetCounters.total, resetCounters.subtitleUnit[0], resetCounters.subtitleUnit[1])} across ${counted(resetCounters.ruleCount, 'rule', 'rules')}`;

  const hasMobileUtilities = isMobile && Boolean(presets || refresh);
  const showCounter = Boolean(counter && counter.total > 0);

  return (
    <>
      <div className="px-3.5 sm:px-5 py-3 md:py-3.5 border-b border-line flex items-center justify-between gap-2 sm:gap-3">
        {/* Left: title + HelpTip, with counter pill stacked underneath on phones and inline (+ quiet Refresh) from md up */}
        <div className="min-w-0 flex flex-col items-start gap-1 md:flex-row md:items-center md:gap-2.5">
          <div className="flex items-center gap-1.5 sm:gap-2 min-w-0">
            <h3 className="text-xs font-semibold text-fg-soft uppercase tracking-wider flex items-center gap-1.5 sm:gap-2 whitespace-nowrap">
              {React.cloneElement(icon, { className: 'w-4 h-4 text-accent-500 shrink-0' })}
              <span>{title}</span>
            </h3>
            <HelpTip topic={title}>{help}</HelpTip>
          </div>
          {showCounter && counter && (
            <span className="text-[11px] px-1.5 py-0.5 rounded-sm bg-success-950/60 border border-success-800 text-success-300 font-mono whitespace-nowrap tabular-nums">
              {counter.total.toLocaleString()} {counter.label}
            </span>
          )}
          {!isMobile && refresh && (
            <IconButton
              variant="ghost"
              size="sm"
              label="Refresh"
              title="Refresh rules"
              disabled={refresh.isLoading}
              onClick={refresh.onRefresh}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${refresh.isLoading ? 'animate-spin' : ''}`} />
            </IconButton>
          )}
        </div>

        {/* Right: Presets (desktop/tablet only), overflow menu trigger, and New Rule */}
        <div ref={actionsRef} className="flex items-center gap-1.5 sm:gap-2 shrink-0">
          {!isMobile && presets && (
            <Button
              variant="secondary"
              onClick={presets.onOpen}
              title={presets.title}
              icon={<Zap className="w-3.5 h-3.5 text-accent-500" />}
            >
              <span>Presets</span>
            </Button>
          )}

          <input
            type="file"
            ref={fileInputRef}
            onChange={onFileImport}
            accept=".json,application/json"
            className="hidden"
          />

          <IconButton
            ref={overflowBtnRef}
            variant="secondary"
            size="md"
            label="More actions"
            data-testid="rule-actions-menu-trigger"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            aria-controls={menuOpen ? menuId : undefined}
            onClick={() => {
              openFocusTargetRef.current = 'first';
              setMenuOpen((v) => !v);
            }}
            onKeyDown={(e) => {
              if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && !menuOpen) {
                e.preventDefault();
                openFocusTargetRef.current = e.key === 'ArrowUp' ? 'last' : 'first';
                setMenuOpen(true);
              }
            }}
          >
            <MoreHorizontal className="w-4 h-4" aria-hidden="true" />
          </IconButton>

          <Button
            variant="primary"
            onClick={onCreateNew}
            title={createTitle}
            icon={<Plus className="w-3.5 h-3.5" />}
            className="max-md:min-h-8"
          >
            <span>New Rule</span>
          </Button>
        </div>
      </div>

      {menuOpen && menuPos && createPortal(
        <>
          <div
            aria-hidden="true"
            data-testid="rule-actions-menu-backdrop"
            data-no-pull-refresh
            className="fixed inset-0 z-40 bg-transparent"
            onClick={(e) => {
              e.stopPropagation();
              closeMenu(true);
            }}
          />
          <div
            ref={menuRef}
            id={menuId}
            role="menu"
            aria-label={`${title} actions`}
            data-testid="rule-actions-menu"
            data-no-pull-refresh
            onKeyDown={handleMenuKeyDown}
            style={{ top: menuPos.top, right: menuPos.right }}
            className="fixed z-50 w-60 max-w-[calc(100vw-1rem)] max-h-[calc(100dvh-1rem)] overflow-y-auto rounded-lg border border-line bg-surface shadow-xl py-1 text-xs font-sans select-none"
          >
            {isMobile && presets && (
              <MenuItem
                align="start"
                icon={<Zap className="w-3.5 h-3.5 mt-0.5 text-accent-500 shrink-0" aria-hidden="true" />}
                onClick={() => {
                  closeMenu(true);
                  presets.onOpen();
                }}
              >
                <span className="flex flex-col gap-0.5 min-w-0">
                  <span className="text-fg font-medium">Browse Presets</span>
                  <span className="text-[11px] text-fg-muted leading-snug">{presets.menuSubtitle}</span>
                </span>
              </MenuItem>
            )}

            {isMobile && refresh && (
              <MenuItem
                disabled={refresh.isLoading}
                icon={
                  <RefreshCw
                    className={`w-3.5 h-3.5 text-fg-muted shrink-0 ${refresh.isLoading ? 'animate-spin' : ''}`}
                    aria-hidden="true"
                  />
                }
                onClick={() => {
                  closeMenu(true);
                  refresh.onRefresh();
                }}
              >
                <span className="text-fg font-medium">Refresh counts</span>
              </MenuItem>
            )}

            {hasMobileUtilities && (
              <div role="separator" className="my-1 border-t border-line-subtle" />
            )}

            <MenuItem
              icon={<Download className="w-3.5 h-3.5 text-fg-muted shrink-0" aria-hidden="true" />}
              onClick={() => {
                closeMenu(true);
                onExportAll();
              }}
            >
              <span className="text-fg font-medium">Export all rules</span>
            </MenuItem>

            <MenuItem
              icon={<Upload className="w-3.5 h-3.5 text-fg-muted shrink-0" aria-hidden="true" />}
              onClick={() => {
                closeMenu(true);
                fileInputRef.current?.click();
              }}
            >
              <span className="text-fg font-medium">Import rules (JSON)</span>
            </MenuItem>

            <div role="separator" className="my-1 border-t border-line-subtle" />

            <MenuItem
              align="start"
              disabled={resetCounters.total === 0}
              icon={<RotateCcw className="w-3.5 h-3.5 mt-0.5 text-fg-muted shrink-0" aria-hidden="true" />}
              onClick={() => {
                closeMenu(true);
                setResetDialogOpen(true);
              }}
            >
              <span className="flex flex-col gap-0.5 min-w-0">
                <span className="text-fg font-medium">Reset all counters</span>
                <span className="text-[11px] text-fg-muted leading-snug">{resetSubtitle}</span>
              </span>
            </MenuItem>
          </div>
        </>,
        document.body,
      )}

      <ConfirmDialog
        isOpen={resetDialogOpen}
        title="Reset all counters?"
        onCancel={() => setResetDialogOpen(false)}
        onConfirm={handleConfirmReset}
        confirmLabel={isResetting ? 'Resetting...' : 'Reset counters'}
        confirmIcon={<RotateCcw className="w-4 h-4" />}
        confirmDisabled={isResetting}
        cancelDisabled={isResetting}
        testId="reset-counters-dialog"
      >
        <p>
          Sets the counters of {counted(resetCounters.ruleCount, resetCounters.ruleNoun, `${resetCounters.ruleNoun}s`)} back to 0, clearing{' '}
          {counted(resetCounters.total, resetCounters.unit[0], resetCounters.unit[1])}. {resetCounters.keeps}
        </p>
      </ConfirmDialog>
    </>
  );
};

import React, { useState, useRef, useEffect, useId, useLayoutEffect } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, Check, X, Search, Plus } from 'lucide-react';
import { FILTER_CLEAR_BUTTON, FILTER_CLEAR_ROOM, filterTriggerClass } from './dropdownStyles.ts';
import { Tooltip } from './Tooltip.tsx';

export interface MultiSelectDropdownProps {
  label: string;
  options: string[];
  selected: string[];
  onChange: (selected: string[]) => void;
  placeholder?: string;
  icon?: React.ReactNode;
  allowCustomInput?: boolean;
  variant?: 'filter' | 'form';
  /** Optional hint shown under the search box, for example when the option list was capped. */
  note?: string;
  /** Form variant: id of the visible label; the trigger is named by it followed by the selection. */
  labelledBy?: string;
  /** Optional second text for an option, shown after it in the list and matched by the search box. */
  optionHint?: (option: string) => string | undefined;
  /**
   * One value at most, for a field that stores a single string: picking or adding a value replaces
   * the selection and closes the list, and there is no Select All.
   */
  singleSelect?: boolean;
}

export const MultiSelectDropdown: React.FC<MultiSelectDropdownProps> = ({
  label,
  options,
  selected,
  onChange,
  placeholder = 'All',
  icon,
  allowCustomInput = true,
  variant = 'filter',
  note,
  labelledBy,
  optionHint,
  singleSelect = false,
}) => {
  const labelId = useId();
  const valueId = useId();
  const [isOpen, setIsOpen] = useState<boolean>(false);
  const [searchTerm, setSearchTerm] = useState<string>('');
  const [coords, setCoords] = useState<{ top: number; left: number; width: number } | null>(null);

  const containerRef = useRef<HTMLDivElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  const isForm = variant === 'form';

  const updatePosition = () => {
    if (!containerRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    let top = rect.bottom + 4;
    let left = rect.left;
    const width = isForm ? Math.max(rect.width, 240) : 256;
    const height = popoverRef.current ? popoverRef.current.offsetHeight : 300;

    if (typeof window !== 'undefined') {
      if (left + width > window.innerWidth - 12) {
        left = Math.max(12, window.innerWidth - width - 12);
      }
      if (top + height > window.innerHeight && rect.top > height) {
        top = Math.max(8, rect.top - height - 4);
      }
    }

    setCoords({ top, left, width });
  };

  const handleToggleOpen = () => {
    if (!isOpen) {
      updatePosition();
      setIsOpen(true);
    } else {
      setIsOpen(false);
    }
  };

  // Sync position on open
  useLayoutEffect(() => {
    if (isOpen) {
      updatePosition();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- updatePosition reads only refs, the window and isForm (fixed while the list is open), so every render's copy does the same
  }, [isOpen]);

  // Update position on window scroll or resize
  useEffect(() => {
    if (!isOpen) return;

    let rafId: number | null = null;
    const handleScrollOrResize = () => {
      if (rafId !== null) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = null;
        updatePosition();
      });
    };

    window.addEventListener('resize', handleScrollOrResize, { passive: true });
    window.addEventListener('scroll', handleScrollOrResize, { passive: true, capture: true });
    return () => {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
      }
      window.removeEventListener('resize', handleScrollOrResize);
      window.removeEventListener('scroll', handleScrollOrResize, true);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- updatePosition reads only refs, the window and isForm (fixed while the list is open); listing it would add the listeners again on every render
  }, [isOpen]);

  // Close on click outside (inspects both trigger container and portaled popover)
  useEffect(() => {
    if (!isOpen) return;
    const handleOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node;
      if (
        containerRef.current &&
        !containerRef.current.contains(target) &&
        popoverRef.current &&
        !popoverRef.current.contains(target)
      ) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutsideClick);
    return () => {
      document.removeEventListener('mousedown', handleOutsideClick);
    };
  }, [isOpen]);

  // Focus search input when opened
  useEffect(() => {
    if (isOpen) {
      const timer = setTimeout(() => {
        searchInputRef.current?.focus();
      }, 0);
      return () => clearTimeout(timer);
    } else {
      setSearchTerm('');
    }
  }, [isOpen]);

  // Handle escape key (capture so it closes dropdown without closing parent modal)
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setIsOpen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    return () => window.removeEventListener('keydown', handleKeyDown, true);
  }, [isOpen]);

  const toggleOption = (option: string) => {
    if (selected.includes(option)) {
      onChange(selected.filter((item) => item !== option));
    } else if (singleSelect) {
      onChange([option]);
      setIsOpen(false);
    } else {
      onChange([...selected, option]);
    }
  };

  const handleClear = (e: React.MouseEvent) => {
    e.stopPropagation();
    onChange([]);
  };

  const handleSelectAll = () => {
    const filtered = options.filter((opt) =>
      opt.toLowerCase().includes(searchTerm.toLowerCase())
    );
    const combined = Array.from(new Set([...selected, ...filtered]));
    onChange(combined);
  };

  const handleAddCustom = () => {
    const trimmed = searchTerm.trim();
    if (trimmed && !selected.includes(trimmed)) {
      onChange(singleSelect ? [trimmed] : [...selected, trimmed]);
      setSearchTerm('');
      if (singleSelect) setIsOpen(false);
    }
  };

  // Ensure any currently selected items are always included in the list so the user can see and toggle them
  const allOptions = React.useMemo(() => {
    const set = new Set(options);
    selected.forEach((s) => set.add(s));
    return Array.from(set);
  }, [options, selected]);

  // Filter options based on search term (an option's hint matches too)
  const filteredOptions = allOptions.filter((opt) => {
    const term = searchTerm.toLowerCase();
    return opt.toLowerCase().includes(term) || (optionHint?.(opt)?.toLowerCase().includes(term) ?? false);
  });

  const hasSearchTerm = searchTerm.trim().length > 0;
  const isSearchTermNew =
    hasSearchTerm &&
    !options.some((opt) => opt.toLowerCase() === searchTerm.trim().toLowerCase()) &&
    !selected.some((opt) => opt.toLowerCase() === searchTerm.trim().toLowerCase());

  // What Enter in the search box ticks: the option named exactly, or the only one the search leaves.
  // Typed text is added as a new value only when no option matches.
  const enterPick = hasSearchTerm
    ? (allOptions.find((opt) => opt.toLowerCase() === searchTerm.trim().toLowerCase()) ??
      (filteredOptions.length === 1 ? filteredOptions[0] : undefined))
    : undefined;

  const renderDropdownMenu = () => (
    <>
      {/* Search Box */}
      <div className="px-2 pb-1.5 border-b border-line-subtle">
        <div className="relative">
          <input
            ref={searchInputRef}
            type="text"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== 'Enter') return;
              if (enterPick) {
                // Ticks it (never unticks), and clears the search for the next one
                e.preventDefault();
                setSearchTerm('');
                if (!selected.includes(enterPick)) toggleOption(enterPick);
                else if (singleSelect) setIsOpen(false);
              } else if (allowCustomInput && isSearchTermNew) {
                e.preventDefault();
                handleAddCustom();
              }
            }}
            placeholder={`Search or add ${label.toLowerCase()}...`}
            className="w-full bg-canvas border border-line rounded-sm px-2 py-1 pl-6 text-[11px] text-fg-strong placeholder-fg-subtle focus:outline-hidden focus:border-accent-500 font-mono"
          />
          <Search className="w-3 h-3 text-fg-subtle absolute left-2 top-2" />
          {searchTerm && (
            <Tooltip content="Clear search">
              <button
                type="button"
                onClick={() => setSearchTerm('')}
                className="absolute right-1.5 top-1.5 text-fg-subtle hover:text-fg-soft"
                aria-label="Clear search"
              >
                <X className="w-3 h-3" />
              </button>
            </Tooltip>
          )}
        </div>
      </div>

      {note && (
        <div className="px-2.5 py-1 text-[10px] text-warning-400 border-b border-line-subtle" data-testid="multiselect-note">
          {note}
        </div>
      )}

      {/* Quick Header Actions */}
      <div className="flex items-center justify-between px-2.5 py-1 text-[10px] text-fg-muted border-b border-line-subtle bg-canvas/50">
        <span>
          {selected.length} of {options.length} selected
        </span>
        <div className="flex items-center gap-2">
          {filteredOptions.length > 0 && !singleSelect && (
            <button
              type="button"
              onClick={handleSelectAll}
              className="hover:text-accent-400 text-fg-muted transition"
            >
              Select All
            </button>
          )}
          {selected.length > 0 && (
            <button
              type="button"
              onClick={() => onChange([])}
              className="hover:text-warning-400 text-fg-muted transition"
            >
              Clear
            </button>
          )}
        </div>
      </div>

      {/* Scrollable Option Items */}
      <div className="max-h-60 overflow-y-auto py-1 font-mono text-xs">
        {/* Custom Input Option if typed value not in list */}
        {allowCustomInput && isSearchTermNew && (
          <div
            onClick={handleAddCustom}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                handleAddCustom();
              }
            }}
            role="button"
            tabIndex={0}
            // Shaded only while Enter adds it: with one option left, that option is shaded instead
            className={`flex items-center gap-2 px-2.5 py-1.5 cursor-pointer ${enterPick ? '' : 'bg-raised/60 '}hover:bg-accent-950/60 text-accent-300 text-[11px] border-b border-line-subtle focus:outline-hidden focus:bg-accent-950/60`}
          >
            <Plus className="w-3 h-3 text-accent-400 shrink-0" />
            <span className="truncate">Add "{searchTerm.trim()}"</span>
          </div>
        )}

        {filteredOptions.length === 0 && !isSearchTermNew ? (
          <div className="px-3 py-3 text-center text-fg-muted text-[11px]">
            {options.length === 0 ? `No ${label.toLowerCase()} discovered yet` : 'No matching items'}
          </div>
        ) : (
          filteredOptions.map((option) => {
            const isChecked = selected.includes(option);
            const isEnterPick = option === enterPick;
            const hint = optionHint?.(option);
            return (
              <div
                key={option}
                onClick={() => toggleOption(option)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggleOption(option);
                  }
                }}
                role="button"
                tabIndex={0}
                aria-pressed={isChecked}
                className={`flex items-center justify-between px-2.5 py-1 cursor-pointer select-none text-[11px] transition focus:outline-hidden focus:bg-raised ${
                  isChecked
                    ? 'bg-accent-950/50 text-accent-200'
                    : isEnterPick
                      ? 'bg-raised text-fg-strong'
                      : 'text-fg-soft hover:bg-raised hover:text-fg-strong'
                }`}
              >
                <span className="truncate pr-2" title={hint ? `${option} (${hint})` : option}>
                  {option}
                  {hint && <span className="text-fg-muted ml-1.5">{hint}</span>}
                </span>
                <div
                  className={`w-3.5 h-3.5 rounded flex items-center justify-center border transition shrink-0 ${
                    isChecked
                      ? 'bg-accent-700 border-accent-500 text-on-fill'
                      : 'border-line-strong bg-canvas'
                  }`}
                >
                  {isChecked && <Check className="w-2.5 h-2.5" />}
                </div>
              </div>
            );
          })
        )}
      </div>
    </>
  );

  return (
    <div
      className={`relative text-left ${isForm ? 'w-full block' : 'inline-block'}`}
      ref={containerRef}
    >
      {/* Dropdown Trigger Button */}
      <div
        onClick={handleToggleOpen}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            handleToggleOpen();
          }
        }}
        className={
          isForm
            ? `w-full h-[34px] flex items-center justify-between bg-canvas border rounded-sm px-3 text-xs cursor-pointer select-none transition focus:outline-hidden focus-visible:border-accent-500 focus-visible:ring-1 focus-visible:ring-accent-500/20 ${
                isOpen
                  ? 'border-accent-500 ring-1 ring-accent-500/20'
                  : 'border-line hover:border-line-stronger text-fg'
              }`
            : filterTriggerClass(isOpen, selected.length > 0)
        }
        role="button"
        tabIndex={0}
        aria-haspopup="listbox"
        aria-expanded={isOpen}
        aria-labelledby={
          isForm
            ? labelledBy
              ? `${labelledBy} ${valueId}`
              : undefined
            : `${labelId} ${valueId}`
        }
      >
        {isForm ? (
          <>
            <div className="flex items-center gap-2 min-w-0 flex-1 mr-2">
              {icon}
              <span
                id={valueId}
                className={`truncate ${
                  selected.length > 0 ? 'text-fg font-mono' : 'text-fg-muted'
                }`}
                title={selected.length > 0 ? selected.join(', ') : placeholder}
              >
                {selected.length === 0 ? placeholder : selected.join(', ')}
              </span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              {/* Room for the clear button, which sits over the trigger rather than inside it */}
              {selected.length > 0 && <span className="w-[18px]" aria-hidden="true" />}
              <ChevronDown
                className={`w-3.5 h-3.5 text-fg-muted transition-transform duration-150 ${
                  isOpen ? 'rotate-180 text-accent-400' : ''
                }`}
              />
            </div>
          </>
        ) : (
          <>
            {icon}
            <span className="inline-flex items-baseline gap-1.5 min-w-0">
              <span id={labelId} className="text-fg-muted font-medium text-[11px] shrink-0">{label}:</span>
              <span
                id={valueId}
                className={`inline-flex items-baseline gap-1 font-mono text-[11px] min-w-0 max-w-[130px] ${
                  selected.length > 0 ? 'text-accent-300 font-medium' : 'text-fg-muted'
                }`}
                title={selected.length > 0 ? selected.join(', ') : placeholder}
              >
                <span className="min-w-0 overflow-clip text-ellipsis whitespace-nowrap">
                  {selected.length === 0 ? placeholder : selected[0]}
                </span>
                {selected.length > 1 && (
                  <>
                    {' '}
                    <span className="shrink-0 whitespace-nowrap">{`(+${selected.length - 1})`}</span>
                  </>
                )}
              </span>
            </span>

            {/* Room for the clear button, which sits over the trigger rather than inside it */}
            {selected.length > 0 && <span className={FILTER_CLEAR_ROOM} aria-hidden="true" />}

            <ChevronDown
              className={`w-3 h-3 shrink-0 text-fg-muted transition-transform duration-150 ${
                isOpen ? 'rotate-180 text-accent-400' : ''
              }`}
            />
          </>
        )}
      </div>

      {!isForm && selected.length > 0 && (
        <Tooltip content={`Clear ${label.toLowerCase()} filter`}>
          <button
            type="button"
            onClick={handleClear}
            className={FILTER_CLEAR_BUTTON}
            aria-label={`Clear ${label.toLowerCase()} filter`}
          >
            <X className="w-3 h-3" />
          </button>
        </Tooltip>
      )}

      {isForm && selected.length > 0 && (
        <Tooltip content="Clear selection">
          <button
            type="button"
            onClick={handleClear}
            className="absolute right-8 top-1/2 -translate-y-1/2 text-fg-muted hover:text-fg p-0.5 rounded-sm hover:bg-raised-strong transition"
            aria-label="Clear selection"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </Tooltip>
      )}

      {/* Popover Dropdown Menu & Click-Away Interceptor */}
      {isOpen && (
        isForm && typeof document !== 'undefined' ? (
          createPortal(
            <>
              {/* Fixed transparent backdrop that captures click-aways to prevent triggering underlying elements */}
              <div
                data-testid="dropdown-backdrop"
                className="fixed inset-0 z-9998 bg-transparent"
                onClick={(e) => {
                  e.stopPropagation();
                  setIsOpen(false);
                }}
              />

              <div
                ref={popoverRef}
                data-no-pull-refresh
                style={{
                  position: 'fixed',
                  top: coords ? `${coords.top}px` : '0px',
                  left: coords ? `${coords.left}px` : '0px',
                  width: coords ? `${coords.width}px` : '300px',
                  maxWidth: 'calc(100vw - 24px)',
                  visibility: coords ? 'visible' : 'hidden',
                }}
                className="bg-surface border border-line rounded-md shadow-2xl z-9999 py-1.5"
              >
                {renderDropdownMenu()}
              </div>
            </>,
            // Inside the dialog around it, if any: content outside an aria-modal dialog is hidden from
            // screen readers and out of reach of its Tab trap. The dialog's overlay is fixed to the
            // viewport, so the fixed popover is still placed against the viewport.
            containerRef.current?.closest('[role="dialog"]') ?? document.body
          )
        ) : (
          <>
            {/* Fixed transparent backdrop that captures click-aways to prevent triggering underlying elements */}
            <div
              data-testid="dropdown-backdrop"
              className="fixed inset-0 z-40 bg-transparent"
              onClick={(e) => {
                e.stopPropagation();
                setIsOpen(false);
              }}
            />

            <div
              ref={popoverRef}
              data-no-pull-refresh
              className="absolute left-0 mt-1 w-64 bg-surface border border-line rounded-md shadow-2xl z-50 py-1.5"
            >
              {renderDropdownMenu()}
            </div>
          </>
        )
      )}
    </div>
  );
};

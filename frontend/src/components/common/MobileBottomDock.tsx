import React, { createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Workflow, Database, Radio, Settings } from 'lucide-react';
import { AppTab } from '../../types.ts';

interface MobileDockContextValue {
  hasProvider: boolean;
  shelfHost: HTMLDivElement | null;
  hasSubTabs: boolean;
  setShelfHost: (el: HTMLDivElement | null) => void;
  registerSubTabs: () => () => void;
  getMainElement: () => HTMLElement | null;
}

const DEFAULT_CONTEXT: MobileDockContextValue = {
  hasProvider: false,
  shelfHost: null,
  hasSubTabs: false,
  setShelfHost: () => {},
  registerSubTabs: () => () => {},
  getMainElement: () => (typeof document !== 'undefined' ? document.querySelector('main') : null),
};

const MobileDockContext = createContext<MobileDockContextValue>(DEFAULT_CONTEXT);

export interface MobileDockProviderProps {
  children: React.ReactNode;
  mainRef?: React.RefObject<HTMLElement | null>;
}

/**
 * Connects `Tabs` (inside `<main>`) to the fixed `MobileBottomDock` (in `Navbar`) below 768 px,
 * so a page's sub-tabs portal directly into the dock's upper shelf and still reset `<main>`'s
 * scroll position on sub-tab switches.
 */
export function MobileDockProvider({ children, mainRef }: MobileDockProviderProps) {
  const [shelfHost, setShelfHostState] = useState<HTMLDivElement | null>(null);
  const [subTabCount, setSubTabCount] = useState(0);

  const setShelfHost = useCallback((el: HTMLDivElement | null) => {
    setShelfHostState(el);
  }, []);

  const registerSubTabs = useCallback(() => {
    setSubTabCount((count) => count + 1);
    return () => {
      setSubTabCount((count) => Math.max(0, count - 1));
    };
  }, []);

  const getMainElement = useCallback((): HTMLElement | null => {
    if (mainRef?.current) return mainRef.current;
    return typeof document !== 'undefined' ? document.querySelector('main') : null;
  }, [mainRef]);

  const value = useMemo<MobileDockContextValue>(
    () => ({
      hasProvider: true,
      shelfHost,
      hasSubTabs: subTabCount > 0,
      setShelfHost,
      registerSubTabs,
      getMainElement,
    }),
    [shelfHost, subTabCount, setShelfHost, registerSubTabs, getMainElement],
  );

  return <MobileDockContext.Provider value={value}>{children}</MobileDockContext.Provider>;
}

export function useMobileDock(): MobileDockContextValue {
  return useContext(MobileDockContext);
}

export interface DockSvgMetrics {
  width: number;
  height: number;
  shelfBottom: number;
  tabLeft: number;
  tabRight: number;
  flushLeft: boolean;
  flushRight: boolean;
  strokeInset?: number;
  cornerRadius?: number;
  filletRadius?: number;
}

const fmt = (n: number): string => String(Number(n.toFixed(2)));

/**
 * Builds one continuous closed SVG silhouette wrapping the upper sub-tab shelf and extending down
 * around the active primary bottom tab via concave fillets. When the active tab sits on an outer
 * edge (`flushLeft` or `flushRight`), that side runs straight from the shelf to the bottom with
 * no notch.
 */
export function buildConnectedDockPath({
  width,
  height,
  shelfBottom,
  tabLeft,
  tabRight,
  flushLeft,
  flushRight,
  strokeInset = 0.5,
  cornerRadius = 10,
  filletRadius = 10,
}: DockSvgMetrics): string {
  const w = Math.round(width);
  const h = Math.round(height);
  const split = Math.round(shelfBottom);
  if (w <= 4 || h <= 4 || split <= 2 || split >= h - 2) return '';

  const s = strokeInset;
  const L = s;
  const R = w - s;
  const T = s;
  const B = h - s;
  const Y = split - s;

  const aL = flushLeft ? L : Math.max(L, Math.round(tabLeft) + s);
  const aR = flushRight ? R : Math.min(R, Math.round(tabRight) - s);
  if (aR - aL <= 4) return '';

  const r = Math.max(0, Math.min(cornerRadius, (Y - T) / 2, (B - Y) / 2, (aR - aL) / 2));
  const fL = flushLeft ? 0 : Math.max(0, Math.min(filletRadius, aL - L - r, B - Y - r));
  const fR = flushRight ? 0 : Math.max(0, Math.min(filletRadius, R - aR - r, B - Y - r));

  const parts: string[] = [
    `M ${fmt(L + r)} ${fmt(T)}`,
    `H ${fmt(R - r)}`,
    `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(R)} ${fmt(T + r)}`,
  ];

  if (flushRight) {
    parts.push(
      `V ${fmt(B - r)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(R - r)} ${fmt(B)}`,
    );
  } else {
    parts.push(
      `V ${fmt(Y - r)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(R - r)} ${fmt(Y)}`,
      `H ${fmt(aR + fR)}`,
    );
    if (fR > 0) {
      parts.push(`A ${fmt(fR)} ${fmt(fR)} 0 0 0 ${fmt(aR)} ${fmt(Y + fR)}`);
    }
    parts.push(
      `V ${fmt(B - r)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(aR - r)} ${fmt(B)}`,
    );
  }

  parts.push(
    `H ${fmt(aL + r)}`,
    `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(aL)} ${fmt(B - r)}`,
  );

  if (flushLeft) {
    parts.push(
      `V ${fmt(T + r)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(L + r)} ${fmt(T)}`,
    );
  } else {
    parts.push(`V ${fmt(Y + fL)}`);
    if (fL > 0) {
      parts.push(`A ${fmt(fL)} ${fmt(fL)} 0 0 0 ${fmt(aL - fL)} ${fmt(Y)}`);
    }
    parts.push(
      `H ${fmt(L + r)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(L)} ${fmt(Y - r)}`,
      `V ${fmt(T + r)}`,
      `A ${fmt(r)} ${fmt(r)} 0 0 1 ${fmt(L + r)} ${fmt(T)}`,
    );
  }

  parts.push('Z');
  return parts.join(' ');
}

const PRIMARY_TABS: { id: AppTab; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
  { id: 'stream', label: 'Console', icon: Radio },
  { id: 'rules', label: 'Operations', icon: Workflow },
  { id: 'storage', label: 'Storage', icon: Database },
  { id: 'settings', label: 'Settings', icon: Settings },
];

export interface MobileBottomDockProps {
  activeTab: AppTab;
  onTabChange: (tab: AppTab) => void;
}

interface MeasuredBox {
  width: number;
  height: number;
  path: string;
}

/**
 * Fixed phone bottom navigation (`< 768 px`). On pages with sub-tabs (`Operations`, `Storage`,
 * `Settings`), a responsive SVG silhouette connects the active primary tab upward around the
 * portalled sub-tab shelf. On `Console`, the single-row bar styles the active button with the
 * matching elevated fill and accent outline.
 */
export function MobileBottomDock({ activeTab, onTabChange }: MobileBottomDockProps) {
  const { hasSubTabs, setShelfHost } = useMobileDock();
  const dockBoxRef = useRef<HTMLDivElement | null>(null);
  const shelfWrapperRef = useRef<HTMLDivElement | null>(null);
  const buttonRefs = useRef<Partial<Record<AppTab, HTMLButtonElement | null>>>({});
  const [measured, setMeasured] = useState<MeasuredBox | null>(null);

  const setShelfNode = useCallback(
    (node: HTMLDivElement | null) => {
      shelfWrapperRef.current = node;
      setShelfHost(node);
    },
    [setShelfHost],
  );

  useLayoutEffect(() => {
    if (!hasSubTabs) {
      setMeasured(null);
      return;
    }

    const activeIndex = PRIMARY_TABS.findIndex((tab) => tab.id === activeTab);
    const measure = () => {
      const dockEl = dockBoxRef.current;
      const shelfEl = shelfWrapperRef.current;
      const btnEl = buttonRefs.current[activeTab];
      if (!dockEl || !shelfEl || !btnEl) {
        setMeasured(null);
        return;
      }
      const dockRect = dockEl.getBoundingClientRect();
      const shelfRect = shelfEl.getBoundingClientRect();
      const btnRect = btnEl.getBoundingClientRect();
      const width = Math.round(dockRect.width);
      const height = Math.round(dockRect.height);
      const path = buildConnectedDockPath({
        width,
        height,
        shelfBottom: shelfRect.bottom - dockRect.top,
        tabLeft: btnRect.left - dockRect.left,
        tabRight: btnRect.right - dockRect.left,
        flushLeft: activeIndex === 0,
        flushRight: activeIndex === PRIMARY_TABS.length - 1,
      });
      setMeasured((prev) =>
        prev && prev.width === width && prev.height === height && prev.path === path
          ? prev
          : { width, height, path },
      );
    };

    measure();

    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    if (observer) {
      if (dockBoxRef.current) observer.observe(dockBoxRef.current);
      if (shelfWrapperRef.current) observer.observe(shelfWrapperRef.current);
    }
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [hasSubTabs, activeTab]);

  return (
    <div
      data-testid="mobile-bottom-dock"
      data-connected={hasSubTabs ? 'true' : 'false'}
      className={`fixed bottom-0 inset-x-0 bg-canvas/95 backdrop-blur-md z-40 px-2 pt-1.5 pb-[calc(0.375rem+env(safe-area-inset-bottom))] select-none ${
        hasSubTabs ? '' : 'border-t border-line'
      }`}
    >
      <div ref={dockBoxRef} className="relative w-full">
        {hasSubTabs && measured && measured.path && (
          <svg
            aria-hidden="true"
            data-testid="mobile-dock-silhouette"
            width={measured.width}
            height={measured.height}
            viewBox={`0 0 ${measured.width} ${measured.height}`}
            className="pointer-events-none absolute inset-0 w-full h-full z-0"
          >
            <path
              d={measured.path}
              fill="var(--color-dock-fill)"
              stroke="var(--color-dock-stroke)"
              strokeWidth={1}
              strokeLinejoin="round"
            />
          </svg>
        )}

        {/* Portal target for the active page's `<Tabs>` below 768 px */}
        <div
          ref={setShelfNode}
          data-testid="mobile-dock-shelf"
          className={hasSubTabs ? 'relative z-10 p-1' : 'hidden'}
        />

        <nav aria-label="Mobile navigation" className="relative z-10 grid grid-cols-4">
          {PRIMARY_TABS.map(({ id, label, icon: Icon }) => {
            const isActive = activeTab === id;
            const activeClass = isActive
              ? hasSubTabs
                ? 'text-accent-400 font-semibold border-transparent'
                : 'text-accent-400 font-semibold bg-dock-fill border-dock-stroke rounded-[10px]'
              : 'text-fg-muted hover:text-fg border-transparent';

            return (
              <button
                key={id}
                ref={(el) => {
                  buttonRefs.current[id] = el;
                }}
                type="button"
                onClick={() => onTabChange(id)}
                className={`flex flex-col items-center justify-center px-1 border text-[10px] font-medium transition-colors cursor-pointer focus:outline-hidden focus-visible:ring-1 focus-visible:ring-accent-500 rounded-[10px] ${
                  hasSubTabs ? 'min-h-12 pt-2 pb-1.5' : 'min-h-11 py-1.5'
                } ${activeClass}`}
              >
                <Icon className="w-4 h-4 mb-0.5 shrink-0" />
                <span>{label}</span>
              </button>
            );
          })}
        </nav>
      </div>
    </div>
  );
}

import React, { useLayoutEffect, useRef } from 'react';

export interface TabItem<T extends string> {
  id: T;
  label: string;
  /** One word shown under the icon below 768 px (`label` when left out); screen readers still get `label`. */
  shortLabel?: string;
  icon: React.ReactElement<{ className?: string }>;
  /** A count or status after the label, from 768 px only. */
  extra?: React.ReactNode;
  /** The rail's heading over this tab and the ones after it, until the next group. Shown from 1280 px only. */
  group?: string;
}

export interface TabsProps<T extends string> {
  /** Names the bar for screen readers ("Settings sections"). */
  label: string;
  items: TabItem<T>[];
  active: T;
  onSelect: (id: T) => void;
}

const TAB_BASE =
  'flex items-center gap-2 px-3 py-1.5 xl:py-2 rounded-lg text-xs font-medium transition cursor-pointer shrink-0 border xl:w-full max-md:min-w-0 max-md:min-h-11 max-md:flex-col max-md:justify-center max-md:gap-0.5 max-md:px-1 max-md:text-[10px]';
const TAB_ACTIVE = 'bg-raised text-accent-400 border-line-strong shadow-xs';
const TAB_IDLE = 'text-fg-muted hover:text-fg hover:bg-surface border-line hover:border-line-strong';
// Idle tabs have no border in the rail (from 1280 px) and in the phone bar (below 768 px), as in the bottom navigation.
const TAB_IDLE_BORDERLESS = 'xl:border-transparent max-md:border-transparent';
/** The phone bar's columns: one per tab, as whole class names so Tailwind finds them. */
const PHONE_COLUMNS: Record<number, string> = {
  1: 'max-md:grid-cols-1',
  2: 'max-md:grid-cols-2',
  3: 'max-md:grid-cols-3',
  4: 'max-md:grid-cols-4',
  5: 'max-md:grid-cols-5',
  6: 'max-md:grid-cols-6',
};
const GROUP_HEADING =
  'hidden xl:block px-3 pb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-muted';

/**
 * A page's sub-tabs. Each tab changes the page's path, so they are a navigation landmark and the
 * chosen tab is marked aria-current. Below 1280 px they are a bar, which in a window at least 500 px tall (`tabs-stick`) stays
 * at the top of the page's scroll area (main) while the page scrolls under it, and scrolls away in a shorter one (a phone held
 * sideways). The 8 px top padding, taken back by the negative margin, keeps the stuck bar off the navbar's edge. From 768 px
 * (`md`, where the main navigation moves from the bottom bar to the top) the bar is a row of pills with full labels and counts; below 768 px it is one row of equal tiles (up to six), each an
 * icon over a one-word label (`shortLabel`), like the bottom navigation, without counts. The full label stays the tab's
 * accessible name.
 * From 1280 px (`xl`) they are a sticky left rail in `TabsLayout`, one tab per row, under the headings of their groups.
 * The page's scroll area (main) is shared by every tab, so a newly shown tab (a click, Back or Forward, or after the
 * unsaved-changes prompt) would open at the old tab's scroll position: each change of `active`, and showing the page,
 * brings it back to the top.
 */
export function Tabs<T extends string>({ label, items, active, onSelect }: TabsProps<T>) {
  const navRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const main = navRef.current?.closest('main');
    if (main && main.scrollTop > 0) main.scrollTop = 0;
  }, [active]);
  return (
    <nav
      ref={navRef}
      aria-label={label}
      className={`grid ${PHONE_COLUMNS[items.length] ?? ''} gap-1 md:flex md:flex-wrap md:items-center md:gap-2 border-b border-line pb-2 tabs-stick:sticky tabs-stick:top-0 tabs-stick:z-20 tabs-stick:-mt-2 tabs-stick:pt-2 bg-canvas xl:flex-col xl:flex-nowrap xl:items-stretch xl:gap-1 xl:border-b-0 xl:pb-0`}
    >
      {items.map((item, index) => {
        const isActive = item.id === active;
        const startsGroup = item.group !== undefined && item.group !== items[index - 1]?.group;
        return (
          <React.Fragment key={item.id}>
            {startsGroup && (
              <div className={`${GROUP_HEADING} ${index > 0 ? 'xl:mt-4' : ''}`}>{item.group}</div>
            )}
            <button
              type="button"
              onClick={() => onSelect(item.id)}
              aria-current={isActive ? 'page' : undefined}
              className={`${TAB_BASE} ${isActive ? TAB_ACTIVE : `${TAB_IDLE} ${TAB_IDLE_BORDERLESS}`}`}
            >
              {React.cloneElement(item.icon, { className: 'w-4 h-4 md:w-3.5 md:h-3.5 shrink-0' })}
              {item.shortLabel !== undefined && item.shortLabel !== item.label ? (
                <>
                  <span aria-hidden="true" className="md:hidden max-w-full truncate">
                    {item.shortLabel}
                  </span>
                  <span className="max-md:sr-only xl:flex-1 xl:text-left">{item.label}</span>
                </>
              ) : (
                <span className="max-md:max-w-full max-md:truncate xl:flex-1 xl:text-left">{item.label}</span>
              )}
              {item.extra !== undefined && <span className="max-md:hidden md:contents">{item.extra}</span>}
            </button>
          </React.Fragment>
        );
      })}
    </nav>
  );
}

export interface TabsLayoutProps {
  /** The page's heading: first, across the page, below 1280 px; at the top of the rail from 1280 px. */
  title: React.ReactNode;
  /** The page's `Tabs`. */
  nav: React.ReactNode;
  /** An error or success banner: above the bar below 1280 px, at the top of the content column beside the rail from 1280 px. */
  notice?: React.ReactNode;
  /** The shown tab's content. */
  children: React.ReactNode;
}

/**
 * Places a page's heading, `Tabs` and the shown tab's content. Below 1280 px: the heading, the banner, the bar and the
 * content in one column, as before. From 1280 px: a 224 px left column holding the heading over the rail, which stay in
 * place together while the content column (the rest of the width, starting level with the heading) scrolls; a window under
 * 500 px tall scrolls them away, as it does the bar (`tabs-stick`). The banner comes first in the markup so the heading and
 * rail can share one sticky box; below 1280 px the heading is put back first with `order`, and the boxes around the heading
 * and rail are `display: contents`, so the bar's sticky box is the whole column as before. The rows are `auto` (banner) and
 * `1fr` (content); the left column spans both, so a banner never moves the rail.
 */
export function TabsLayout({ title, nav, notice, children }: TabsLayoutProps) {
  const hasNotice = Boolean(notice);
  return (
    <div className="flex flex-col gap-6 sm:gap-8 xl:grid xl:grid-cols-[14rem_minmax(0,1fr)] xl:grid-rows-[auto_1fr] xl:gap-x-7 xl:gap-y-6">
      {hasNotice && <div className="xl:col-start-2 xl:row-start-1">{notice}</div>}
      <div className="contents xl:block xl:col-start-1 xl:row-start-1 xl:row-span-2">
        <div className="contents xl:block xl:tabs-stick:sticky xl:tabs-stick:top-6 xl:z-20">
          <div className="max-xl:-order-1 xl:mb-6">{title}</div>
          {nav}
        </div>
      </div>
      <div className={`min-w-0 space-y-6 sm:space-y-8 xl:col-start-2 ${hasNotice ? 'xl:row-start-2' : 'xl:row-start-1 xl:row-span-2'}`}>
        {children}
      </div>
    </div>
  );
}

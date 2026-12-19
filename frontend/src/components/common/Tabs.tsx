import React, { useLayoutEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { ChevronRight } from 'lucide-react';
import { useMediaQuery } from '../../utils/hooks.ts';
import { useMobileDock } from './MobileBottomDock.tsx';

export interface TabItem<T extends string> {
  id: T;
  label: string;
  /** Short label shown in the phone bottom dock shelf below 768 px (`label` when left out); screen readers still get `label`. */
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
  'flex items-center gap-2 px-3 py-1.5 xl:py-2 rounded-lg text-xs font-medium transition cursor-pointer shrink-0 border xl:w-full';
const TAB_ACTIVE = 'bg-raised text-accent-400 border-line-strong shadow-xs';
const TAB_IDLE = 'text-fg-muted hover:text-fg hover:bg-surface border-line hover:border-line-strong xl:border-transparent';
const GROUP_HEADING =
  'hidden xl:block px-3 pb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-muted';

/** Equal columns for 1 to 5 tabs in the phone bottom dock shelf, as whole class names so Tailwind finds them. */
const MOBILE_GRID_COLUMNS: Record<number, string> = {
  1: 'grid-cols-1',
  2: 'grid-cols-2',
  3: 'grid-cols-3',
  4: 'grid-cols-4',
  5: 'grid-cols-5',
};

/**
 * A page's sub-tabs. Each tab changes the page's path, so they are a navigation landmark and the
 * chosen tab is marked aria-current.
 * - Below 768 px (`max-md`): pure text-only labels portalled into the connected two-level bottom
 *   dock (`MobileBottomDock.tsx`) directly above the primary bottom navigation: equal edge-to-edge
 *   columns for up to 5 tabs, and a horizontal-scroll pill strip fallback if any page ever exceeds
 *   5 sub-tabs. Icons, counts, badges and group headings are left out there, while screen readers
 *   keep each item's full `label` and `aria-current="page"`.
 * - From 768 px (`md`, where the main navigation moves to the top navbar) to 1279 px: a wrapping
 *   row of pills with icons, full labels and counts/statuses, sticky at the top of `<main>` in a
 *   window at least 500 px tall (`tabs-stick`).
 * - From 1280 px (`xl`): a sticky left rail in `TabsLayout`, one tab per row under group headings.
 *
 * The page's scroll area (`<main>`) is shared by every tab, so each change of `active`, and showing
 * the page, brings `<main>` back to the top even when the shelf is portalled into the bottom dock.
 */
export function Tabs<T extends string>({ label, items, active, onSelect }: TabsProps<T>) {
  const navRef = useRef<HTMLElement>(null);
  const isMobile = useMediaQuery('(max-width: 767px)');
  const { hasProvider, shelfHost, registerSubTabs, getMainElement } = useMobileDock();

  useLayoutEffect(() => {
    if (!isMobile || !hasProvider || !shelfHost) return;
    return registerSubTabs();
  }, [isMobile, hasProvider, shelfHost, registerSubTabs]);

  useLayoutEffect(() => {
    const main = navRef.current?.closest('main') ?? getMainElement();
    if (main && main.scrollTop > 0) main.scrollTop = 0;
  }, [active, getMainElement]);

  if (isMobile) {
    const isScrollable = items.length > 5;
    const shelfLayout = isScrollable
      ? 'flex items-center gap-1 overflow-x-auto w-full'
      : `grid ${MOBILE_GRID_COLUMNS[items.length] ?? 'grid-cols-5'} gap-0.5 w-full`;

    const mobileNav = (
      <nav ref={navRef} aria-label={label} className={shelfLayout}>
        {items.map((item) => {
          const isActive = item.id === active;
          const hasShortLabel = item.shortLabel !== undefined && item.shortLabel !== item.label;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelect(item.id)}
              aria-current={isActive ? 'page' : undefined}
              className={`flex items-center justify-center min-h-10 rounded-lg text-[11px] sm:text-xs transition cursor-pointer focus:outline-hidden focus-visible:ring-1 focus-visible:ring-accent-500 ${
                isScrollable ? 'shrink-0 px-3' : 'min-w-0 px-0.5 min-[390px]:px-1'
              } ${
                isActive
                  ? 'bg-accent-900/50 light:bg-accent-950 text-accent-400 font-semibold'
                  : 'text-fg-muted hover:text-fg font-medium'
              }`}
            >
              {hasShortLabel ? (
                <>
                  <span aria-hidden="true" className="truncate whitespace-nowrap">
                    {item.shortLabel}
                  </span>
                  <span className="sr-only">{item.label}</span>
                </>
              ) : (
                <span className="truncate whitespace-nowrap">{item.label}</span>
              )}
            </button>
          );
        })}
      </nav>
    );

    if (hasProvider) {
      return shelfHost ? createPortal(mobileNav, shelfHost) : null;
    }
    return mobileNav;
  }

  return (
    <nav
      ref={navRef}
      aria-label={label}
      className="flex flex-wrap items-center gap-2 border-b border-line pb-2 tabs-stick:sticky tabs-stick:top-0 tabs-stick:z-20 tabs-stick:-mt-2 tabs-stick:pt-2 bg-canvas xl:flex-col xl:flex-nowrap xl:items-stretch xl:gap-1 xl:border-b-0 xl:pb-0"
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
              className={`${TAB_BASE} ${isActive ? TAB_ACTIVE : TAB_IDLE}`}
            >
              {React.cloneElement(item.icon, { className: 'w-3.5 h-3.5 shrink-0' })}
              <span className="xl:flex-1 xl:text-left">{item.label}</span>
              {item.extra}
            </button>
          </React.Fragment>
        );
      })}
    </nav>
  );
}

export interface TabsLayoutProps {
  /** The page's section heading: at the top of the left rail from 1280 px, and used below 1280 px when `activeLabel` is omitted. */
  title: React.ReactNode;
  /** The page's `Tabs`. */
  nav: React.ReactNode;
  /** An error or success banner: above the bar below 1280 px, at the top of the content column beside the rail from 1280 px. */
  notice?: React.ReactNode;
  /** Active sub-tab's full label: shown as a breadcrumb below 1280 px and as a plain-text heading above the content cards from 1280 px. */
  activeLabel?: string;
  /** Parent label shown before `activeLabel` in the `< 1280 px` breadcrumb (for example "Storage", "Settings", "Rules" or "Operations"). */
  breadcrumbParent?: string;
  /** Leading accent icon for the `< 1280 px` breadcrumb heading. */
  icon?: React.ReactElement<{ className?: string }>;
  /** The shown tab's content. */
  children: React.ReactNode;
}

/**
 * Places a page's heading, `Tabs` and the shown tab's content. Below 768 px: `Tabs` portals into the
 * bottom dock, leaving the breadcrumb heading, optional banner and content with a 12 px vertical gap
 * (`gap-3`). From 768 px to 1279 px: breadcrumb heading, banner, sticky pill bar and content
 * (`md:gap-8`). From 1280 px: a 224 px left column holding the section heading over the sticky rail,
 * beside a content column headed by the active sub-tab's plain-text name; a window under 500 px tall
 * scrolls the rail away (`tabs-stick`).
 */
export function TabsLayout({
  title,
  nav,
  notice,
  activeLabel,
  breadcrumbParent,
  icon,
  children,
}: TabsLayoutProps) {
  const hasNotice = Boolean(notice);
  const isDesktop = useMediaQuery('(min-width: 1280px)');
  const hasDesktopHeading = isDesktop && Boolean(activeLabel);
  const headingNode =
    !isDesktop && activeLabel ? (
      <div>
        <h2 className="text-base font-bold text-fg-strong flex items-center gap-1.5 min-w-0">
          {icon && React.cloneElement(icon, { className: 'w-5 h-5 text-accent-500 shrink-0 mr-0.5' })}
          {breadcrumbParent && (
            <>
              <span className="text-fg-muted font-semibold shrink-0">{breadcrumbParent}</span>
              {' '}
              <span className="sr-only">/</span>
              {' '}
              <ChevronRight aria-hidden="true" className="w-4 h-4 text-fg-subtle shrink-0" />
            </>
          )}
          <span className="truncate">{activeLabel}</span>
        </h2>
      </div>
    ) : (
      title
    );

  return (
    <div
      className={`flex flex-col gap-3 md:gap-8 xl:grid xl:grid-cols-[14rem_minmax(0,1fr)] xl:gap-x-7 ${
        hasDesktopHeading ? 'xl:grid-rows-[auto_auto_1fr] xl:gap-y-0' : 'xl:grid-rows-[auto_1fr] xl:gap-y-6'
      }`}
    >
      {hasNotice && (
        <div
          className={
            hasDesktopHeading
              ? 'xl:col-start-2 xl:row-start-2 xl:mb-6'
              : 'xl:col-start-2 xl:row-start-1'
          }
        >
          {notice}
        </div>
      )}
      <div
        className={`contents xl:block xl:col-start-1 xl:row-start-1 ${
          hasDesktopHeading ? 'xl:row-span-3' : 'xl:row-span-2'
        }`}
      >
        <div className="contents xl:block xl:tabs-stick:sticky xl:tabs-stick:top-6 xl:z-20">
          <div className="max-xl:-order-1 xl:mb-6">{headingNode}</div>
          {nav}
        </div>
      </div>
      {hasDesktopHeading && (
        <h2 className="text-base font-bold text-fg-strong leading-6 xl:col-start-2 xl:row-start-1 xl:mb-6">
          {activeLabel}
        </h2>
      )}
      <div
        className={`min-w-0 xl:col-start-2 ${
          hasDesktopHeading
            ? 'xl:row-start-3'
            : hasNotice
              ? 'xl:row-start-2'
              : 'xl:row-start-1 xl:row-span-2'
        }`}
      >
        <div className="space-y-6 sm:space-y-8">{children}</div>
      </div>
    </div>
  );
}

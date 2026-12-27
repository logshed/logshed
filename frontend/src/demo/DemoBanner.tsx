import React, { useEffect, useRef, useState } from 'react';
import { Button } from '../components/common/Button.tsx';
import { useMediaQuery } from '../utils/hooks.ts';

/** The search is the start of the failed backup's message in generator.ts, so it also finds the line that started it. */
const THINGS_TO_TRY = [
  { label: 'Find out why the backup failed', url: `/?${new URLSearchParams({ q: 'Backup of VM 102' })}` },
  { label: 'Get told when it happens again', url: '/operations/rules' },
  { label: 'See what makes the most noise', url: '/?view=patterns' },
];

/** Shows a page inside the app: loading it would reset the visitor's changes. */
function openInApp(url: string) {
  // The page already shown gets no second history entry, so Back still leads to the page before it
  if (window.location.pathname + window.location.search !== url) window.history.pushState(null, '', url);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

/**
 * A small note over the app that says this is a demo with made-up data, and what to try in it. It floats, so
 * the app's layout is unchanged. Closed, it is a button that opens it again; on a phone it starts closed.
 */
export const DemoBanner: React.FC = () => {
  const isPhone = useMediaQuery('(max-width: 767px)');
  const [open, setOpen] = useState(!isPhone);
  const openButtonRef = useRef<HTMLButtonElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  // The button just pressed goes away, which would drop the keyboard focus to the page
  const toggledRef = useRef(false);
  useEffect(() => {
    if (toggledRef.current) (open ? closeButtonRef : openButtonRef).current?.focus();
  }, [open]);
  const show = (next: boolean) => {
    toggledRef.current = true;
    setOpen(next);
  };

  const follow = (e: React.MouseEvent<HTMLAnchorElement>, url: string) => {
    // A new tab or window is left to the browser
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    openInApp(url);
    // The open note would cover what the link shows
    if (isPhone) show(false);
  };

  // Hidden while a dialog is open: it would cover the dialog's buttons, and its links would change the page behind it
  const place = '[body:has([aria-modal=true])_&]:hidden fixed left-3 z-100';
  if (!open) {
    // Above the bar the Console shows at the bottom while logs are selected
    return (
      <div className={`${place} bottom-[calc(8.75rem+env(safe-area-inset-bottom))] md:bottom-16`}>
        <Button ref={openButtonRef} variant="primary" size="sm" onClick={() => show(true)}>Demo: try this</Button>
      </div>
    );
  }
  return (
    <div role="note" className={`${place} bottom-[calc(7.5rem+env(safe-area-inset-bottom))] md:bottom-3 right-3 sm:right-auto sm:max-w-md rounded-lg bg-accent-950/95 border border-accent-700 text-accent-100 text-xs sm:text-sm px-3 py-2 shadow-lg flex items-start gap-3`}>
      <div className="flex-1 space-y-2">
        <p>
          <strong className="font-semibold">LogShed demo.</strong> The logs, hosts and AI answers are made up, nothing leaves your browser, and your changes reset when you reload.{' '}
          <a href="https://logshed.dev/#quickstart" className="underline hover:text-fg-max">Install LogShed</a>
        </p>
        <div>
          <p className="font-semibold">Try this:</p>
          <ul className="list-disc pl-5">
            {THINGS_TO_TRY.map(({ label, url }) => (
              <li key={url}>
                <a href={url} onClick={(e) => follow(e, url)} className="inline-block py-0.5 max-md:py-1.5 underline hover:text-fg-max">{label}</a>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <button ref={closeButtonRef} type="button" onClick={() => show(false)} className="text-accent-300 hover:text-fg-max px-1 max-md:min-w-8 max-md:min-h-8" aria-label="Hide the demo note">×</button>
    </div>
  );
};

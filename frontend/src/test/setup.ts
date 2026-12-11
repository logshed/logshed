import '@testing-library/jest-dom/vitest';
import { configure } from '@testing-library/react';
import { notifyManager } from '@tanstack/react-query';

// The hidden copies of tooltip and help text, which screen readers read as descriptions, are not
// text on the page: text queries skip them (find an element by its tooltip with tooltipQueries.ts)
configure({ defaultIgnore: 'script, style, [data-tooltip-text]' });

// A query's answer reaches its component on a microtask rather than a zero-delay timer, so it
// arrives within an awaited act() as a plain awaited promise does, with real or fake timers
notifyManager.setScheduler(queueMicrotask);

// Mock ResizeObserver for Recharts & Virtualizer
class ResizeObserverMock {
  observe() {}
  unobserve() {}
  disconnect() {}
}
global.ResizeObserver = ResizeObserverMock as any;

// Mock matchMedia. Files with no DOM (`// @vitest-environment node`) have no window.
if (typeof window !== 'undefined') {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => {},
    }),
  });
}

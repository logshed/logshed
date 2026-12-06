import '@testing-library/jest-dom/vitest';
import { configure } from '@testing-library/react';

// The hidden copies of tooltip and help text, which screen readers read as descriptions, are not
// text on the page: text queries skip them (find an element by its tooltip with tooltipQueries.ts)
configure({ defaultIgnore: 'script, style, [data-tooltip-text]' });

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

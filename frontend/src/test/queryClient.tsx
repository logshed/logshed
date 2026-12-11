import React from 'react';
import { render, RenderOptions } from '@testing-library/react';
import { QueryProvider } from '../api/queryClient.tsx';

/** Renders a component that loads through queries, with a client of its own (no cache shared between tests). */
export function renderWithQuery(ui: React.ReactElement, options?: Omit<RenderOptions, 'wrapper'>) {
  return render(ui, { ...options, wrapper: QueryProvider });
}

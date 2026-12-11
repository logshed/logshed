import React, { useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

/**
 * The web UI's query client. A failed load is shown at once rather than retried, and a query loads
 * again only when its screen asks (a save, a Refresh button or its own polling), not on window focus:
 * the loading behaviour the screens had before they moved to queries.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false },
      mutations: { retry: false },
    },
  });
}

/**
 * Gives its children a query client of their own. Mounted inside the signed-in app, so signing out
 * drops every cached answer with it.
 */
export const QueryProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [client] = useState(createQueryClient);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
};

import { QueryClient } from '@tanstack/react-query';

/**
 * Single application-scoped query client. Stale time keeps list pages
 * responsive; mutations invalidate explicitly where server state changes.
 */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});
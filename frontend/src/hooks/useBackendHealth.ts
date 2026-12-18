import { useQuery } from '@tanstack/react-query';
import { healthUrl } from '../api/client';

/** Lifecycle of the backend availability probe shown in the shell. */
export type BackendHealthState = 'checking' | 'ready' | 'unavailable';

/** Poll interval for the health probe (milliseconds). */
const HEALTH_POLL_INTERVAL_MS = 30_000;

/**
 * Polls the backend liveness endpoint (`GET /health`) and maps the result to
 * the sidebar/Settings indicator states. Only real probe results are shown:
 * a failed probe reads "unavailable", never a simulated "ready".
 */
export function useBackendHealth() {
  const query = useQuery({
    queryKey: ['backend', 'health'],
    queryFn: async ({ signal }) => {
      // In packaged Tauri builds this awaits the supervisor runtime config;
      // a null URL means the backend origin is not (yet) resolvable, which
      // is reported as "unavailable" instead of probing a blocked origin.
      const url = await healthUrl();
      if (url === null) {
        throw new Error('Backend health endpoint is not resolvable yet.');
      }
      const response = await fetch(url, { signal });
      if (!response.ok) {
        throw new Error(`Backend health check failed (HTTP ${response.status}).`);
      }
      return true;
    },
    retry: false,
    staleTime: 10_000,
    refetchInterval: HEALTH_POLL_INTERVAL_MS,
  });

  const state: BackendHealthState = query.isPending
    ? 'checking'
    : query.isError
      ? 'unavailable'
      : 'ready';

  return { state, retry: () => void query.refetch() } as const;
}
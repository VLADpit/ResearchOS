import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchLibraryState, fetchLibraryStates, patchLibraryState } from '../api/workspace';
import type {
  PaperLibraryState,
  PatchLibraryStateRequest,
  ReadStatus,
} from '../types/api';

export const libraryStateKeys = {
  all: ['library-state'] as const,
  detail: (paperId: number) => [...libraryStateKeys.all, paperId] as const,
  batch: (paperIds: number[]) => [...libraryStateKeys.all, 'batch', [...paperIds].sort((a, b) => a - b)] as const,
};

/** Library state of one paper; defaults when never saved. */
export function useLibraryState(paperId: number | null) {
  return useQuery({
    queryKey: libraryStateKeys.detail(paperId ?? -1),
    queryFn: ({ signal }) => fetchLibraryState(paperId as number, signal),
    enabled: paperId !== null && paperId > 0,
  });
}

/**
 * Batch library states of several papers in a single request
 * (`GET /api/v1/papers/library-states`), replacing the previous per-paper
 * `useQueries` fan-out (N+1). Use `indexStatesById` on the result to look
 * states up by `paper_id`.
 */
export function useLibraryStates(paperIds: number[]) {
  return useQuery({
    queryKey: libraryStateKeys.batch(paperIds),
    queryFn: async ({ signal }) => {
      const response = await fetchLibraryStates(paperIds, signal);
      return response.items;
    },
    enabled: paperIds.length > 0,
  });
}

/** Index a batch response by `paper_id` for O(1) card lookups. */
export function indexStatesById(
  states: PaperLibraryState[],
): Record<number, PaperLibraryState> {
  return Object.fromEntries(states.map((state) => [state.paper_id, state]));
}

const READ_STATUS_CYCLE: Readonly<Record<ReadStatus, ReadStatus>> = {
  unread: 'in_progress',
  in_progress: 'read',
  read: 'unread',
};

/**
 * Mutation for partially updating library state with an optimistic update and
 * automatic rollback on error. The caller is responsible for surfacing the
 * returned `error` (inline panel, never `alert`).
 */
export function usePatchLibraryState() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      paperId,
      patch,
    }: {
      paperId: number;
      patch: PatchLibraryStateRequest;
    }) => patchLibraryState(paperId, patch),
    onMutate: async ({ paperId, patch }) => {
      await queryClient.cancelQueries({ queryKey: libraryStateKeys.detail(paperId) });

      const previous = queryClient.getQueryData<PaperLibraryState>(
        libraryStateKeys.detail(paperId),
      );

      const optimistic: PaperLibraryState = {
        paper_id: paperId,
        is_favorite: patch.is_favorite ?? previous?.is_favorite ?? false,
        read_status: patch.read_status ?? previous?.read_status ?? 'unread',
      };
      queryClient.setQueryData(libraryStateKeys.detail(paperId), optimistic);

      return { previous, paperId };
    },
    onError: (_error, vars, context) => {
      queryClient.setQueryData(
        libraryStateKeys.detail(vars.paperId),
        context?.previous ?? undefined,
      );
    },
    onSettled: (_data, _error, vars) => {
      // Reflect the authoritative server state everywhere it is cached
      // (LibraryPage and PaperDetailPage share the same query key).
      void queryClient.invalidateQueries({
        queryKey: libraryStateKeys.detail(vars.paperId),
      });
      void queryClient.invalidateQueries({ queryKey: libraryStateKeys.all });
    },
  });
}

/** Next read status in the unread -> in_progress -> read -> unread cycle. */
export function cycleReadStatus(status: ReadStatus): ReadStatus {
  return READ_STATUS_CYCLE[status];
}
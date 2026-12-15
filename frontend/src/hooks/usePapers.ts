import { useMutation, useQuery } from '@tanstack/react-query';
import { fetchPaper, fetchPapers, searchPapers } from '../api/papers';
import { queryClient } from '../lib/queryClient';
import type { PaperSearchRequest } from '../types/api';

export const paperKeys = {
  all: ['papers'] as const,
  list: (page: number) => ['papers', 'list', page] as const,
  detail: (paperId: number) => ['papers', 'detail', paperId] as const,
};

/** Paginated local research library. */
export function usePapers(page: number) {
  return useQuery({
    queryKey: paperKeys.list(page),
    queryFn: ({ signal }) => fetchPapers(page, 20, signal),
  });
}

/** Single paper by local ID. */
export function usePaper(paperId: number) {
  return useQuery({
    queryKey: paperKeys.detail(paperId),
    queryFn: ({ signal }) => fetchPaper(paperId, signal),
    enabled: Number.isInteger(paperId) && paperId > 0,
  });
}

/**
 * Paper Discovery search mutation. The backend persists results into the
 * local library, so a successful search invalidates the library listing.
 */
export function usePaperSearch() {
  return useMutation({
    mutationFn: (request: PaperSearchRequest) => searchPapers(request),
    onSuccess: () => {
      // Search results are persisted server-side; refresh the library list.
      void queryClient.invalidateQueries({ queryKey: paperKeys.all });
    },
  });
}
import { useMutation, useQuery } from '@tanstack/react-query';
import { fetchPaper, fetchPapers, searchPapers } from '../api/papers';
import { queryClient } from '../lib/queryClient';
import type { PaperListQuery, PaperSearchRequest } from '../types/api';

export const paperKeys = {
  all: ['papers'] as const,
  list: (query: PaperListQuery) => ['papers', 'list', query] as const,
  detail: (paperId: number) => ['papers', 'detail', paperId] as const,
};

/**
 * Paginated local research library. Filters (`q`, `is_favorite`,
 * `read_status`) and `sort` are part of the server request and of the query
 * key: TanStack Query caches each filter combination separately, and the
 * response `total` already describes the filtered set.
 */
export function usePapers(query: PaperListQuery) {
  return useQuery({
    queryKey: paperKeys.list(query),
    queryFn: ({ signal }) => fetchPapers(query, signal),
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
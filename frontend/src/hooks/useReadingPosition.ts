import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchReadingPosition, saveReadingPosition } from '../api/workspace';
import type { ReadingPosition, ReadingPositionUpdateRequest } from '../types/api';

export const readingPositionKeys = {
  all: ['reading-position'] as const,
  detail: (paperId: number) => [...readingPositionKeys.all, paperId] as const,
};

/**
 * Saved reading position of one paper; `data` is `null` when the user has
 * not started reading. A backend outage surfaces as a query error and is
 * never treated as "no position": the reader simply starts from the top.
 */
export function useReadingPosition(paperId: number | null) {
  return useQuery({
    queryKey: readingPositionKeys.detail(paperId ?? -1),
    queryFn: ({ signal }) => fetchReadingPosition(paperId as number, signal),
    enabled: paperId !== null && paperId > 0,
    retry: false,
  });
}

/**
 * Mutation saving (PUT) the reading position of one paper. The saved row is
 * written into the query cache only after the backend confirms it, so the UI
 * never shows a successful save before persistence.
 */
export function useSaveReadingPosition(paperId: number | null) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (position: ReadingPositionUpdateRequest) =>
      saveReadingPosition(paperId as number, position),
    onSuccess: (saved: ReadingPosition) => {
      queryClient.setQueryData(readingPositionKeys.detail(paperId as number), saved);
    },
  });
}
import { apiRequest } from './client';
import type {
  PaperLibraryState,
  PaperLibraryStateBatchResponse,
  PatchLibraryStateRequest,
  ReadingPosition,
  ReadingPositionUpdateRequest,
} from '../types/api';

/** Current library state of one paper (defaults when never saved). */
export function fetchLibraryState(paperId: number, signal?: AbortSignal) {
  return apiRequest<PaperLibraryState>(
    `/papers/${paperId}/library-state`,
    { signal },
  );
}

/**
 * Batch-fetch the library state of several papers in one request
 * (`GET /api/v1/papers/library-states`), removing the N+1 pattern from
 * list views. Papers without a saved state come back with defaults
 * (not favorite, unread); unknown IDs are omitted by the backend.
 */
export function fetchLibraryStates(
  paperIds: number[],
  signal?: AbortSignal,
): Promise<PaperLibraryStateBatchResponse> {
  const params = new URLSearchParams();
  for (const paperId of paperIds) {
    params.append('paper_ids', String(paperId));
  }
  return apiRequest<PaperLibraryStateBatchResponse>(
    `/papers/library-states?${params.toString()}`,
    { signal },
  );
}

/**
 * Partially update the library state of one paper. Only provided fields are
 * changed; the body must contain at least one of `is_favorite`/`read_status`.
 */
export function patchLibraryState(
  paperId: number,
  patch: PatchLibraryStateRequest,
  signal?: AbortSignal,
) {
  return apiRequest<PaperLibraryState>(`/papers/${paperId}/library-state`, {
    method: 'PATCH',
    json: patch,
    signal,
  });
}

/**
 * Saved reading position of one paper, or `null` when the user has not
 * started reading (or the position was deleted).
 */
export function fetchReadingPosition(paperId: number, signal?: AbortSignal) {
  return apiRequest<ReadingPosition | null>(`/papers/${paperId}/reading-position`, {
    signal,
  });
}

/** Save or fully replace the reading position of one paper. */
export function saveReadingPosition(
  paperId: number,
  position: ReadingPositionUpdateRequest,
  signal?: AbortSignal,
) {
  return apiRequest<ReadingPosition>(`/papers/${paperId}/reading-position`, {
    method: 'PUT',
    json: position,
    signal,
  });
}

/** Delete the saved reading position (repeated deletes are safe no-ops). */
export function deleteReadingPosition(paperId: number) {
  return apiRequest<void>(`/papers/${paperId}/reading-position`, { method: 'DELETE' });
}
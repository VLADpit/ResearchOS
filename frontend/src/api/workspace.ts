import { apiRequest } from './client';
import type {
  PaperLibraryState,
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
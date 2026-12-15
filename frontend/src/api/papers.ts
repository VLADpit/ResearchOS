import { apiRequest } from './client';
import type { Paper, PaperSearchRequest, PaperSearchResponse } from '../types/api';

/** List the locally persisted research library. */
export function fetchPapers(page: number, perPage = 20, signal?: AbortSignal) {
  return apiRequest<PaperSearchResponse>(
    `/papers?page=${page}&per_page=${perPage}`,
    { signal },
  );
}

/** Retrieve a single locally stored paper. */
export function fetchPaper(paperId: number, signal?: AbortSignal) {
  return apiRequest<Paper>(`/papers/${paperId}`, { signal });
}

/**
 * Search external scholarly sources. The backend persists the results into
 * the local library, so search results are available in the library without
 * an additional "save" call.
 */
export function searchPapers(request: PaperSearchRequest, signal?: AbortSignal) {
  return apiRequest<PaperSearchResponse>('/papers/search', {
    method: 'POST',
    json: { page: 1, per_page: 20, ...request },
    signal,
  });
}
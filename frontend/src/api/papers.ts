import { apiRequest } from './client';
import type {
  Paper,
  PaperListQuery,
  PaperSearchRequest,
  PaperSearchResponse,
} from '../types/api';

/**
 * List the locally persisted research library. Filters, search and sorting
 * are server-side: `q`/`is_favorite`/`read_status`/`sort` are forwarded to
 * `GET /api/v1/papers`, and the returned `total` reflects the filtered set.
 */
export function fetchPapers(query: PaperListQuery = {}, signal?: AbortSignal) {
  const params = new URLSearchParams();
  params.set('page', String(query.page ?? 1));
  params.set('per_page', String(query.per_page ?? 20));
  const search = query.q?.trim();
  if (search) {
    params.set('q', search);
  }
  if (query.is_favorite !== undefined) {
    params.set('is_favorite', String(query.is_favorite));
  }
  if (query.read_status !== undefined) {
    params.set('read_status', query.read_status);
  }
  if (query.sort !== undefined) {
    params.set('sort', query.sort);
  }
  return apiRequest<PaperSearchResponse>(`/papers?${params.toString()}`, { signal });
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
import { apiRequest } from './client';
import type {
  TranslateResponse,
  TranslatedSegmentListResponse,
  TranslationRun,
  TranslationRunListResponse,
} from '../types/api';

/** Translation run history of one structured artifact (newest first). */
export function fetchTranslationRuns(
  documentId: number,
  structuredExtractionId: number,
  signal?: AbortSignal,
) {
  return apiRequest<TranslationRunListResponse>(
    `/documents/${documentId}/structured-extractions/${structuredExtractionId}/translations`,
    { signal },
  );
}

/** Enqueue one translation run over one structured artifact (202/200). */
export function enqueueTranslation(
  documentId: number,
  structuredExtractionId: number,
  signal?: AbortSignal,
) {
  return apiRequest<TranslateResponse>(
    `/documents/${documentId}/structured-extractions/${structuredExtractionId}/translate`,
    { method: 'POST', json: {}, signal },
  );
}

/** One translation run scoped to the document (status polling). */
export function fetchTranslationRun(
  documentId: number,
  runId: number,
  signal?: AbortSignal,
) {
  return apiRequest<TranslationRun>(`/documents/${documentId}/translations/${runId}`, { signal });
}

/** One page of a run's translated segments (deterministic total order). */
export function fetchTranslationSegments(
  documentId: number,
  runId: number,
  page = 1,
  perPage = 100,
  signal?: AbortSignal,
) {
  return apiRequest<TranslatedSegmentListResponse>(
    `/documents/${documentId}/translations/${runId}/segments?page=${page}&per_page=${perPage}`,
    { signal },
  );
}
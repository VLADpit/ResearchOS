import { apiRequest } from './client';
import type { TranslationRunListResponse } from '../types/api';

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
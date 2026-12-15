import { apiRequest } from './client';
import type {
  DocumentListResponse,
  DocumentRecord,
  LatestExtractionResponse,
  LatestStructuredExtractionResponse,
} from '../types/api';

/** List documents attached to a paper. */
export function fetchPaperDocuments(paperId: number, page = 1, perPage = 20, signal?: AbortSignal) {
  return apiRequest<DocumentListResponse>(
    `/papers/${paperId}/documents?page=${page}&per_page=${perPage}`,
    { signal },
  );
}

/** Retrieve one document by ID. */
export function fetchDocument(documentId: number, signal?: AbortSignal) {
  return apiRequest<DocumentRecord>(`/documents/${documentId}`, { signal });
}

/** Latest successful extraction result of a document (availability flag). */
export function fetchLatestExtraction(documentId: number, signal?: AbortSignal) {
  return apiRequest<LatestExtractionResponse>(`/documents/${documentId}/extraction`, { signal });
}

/** Latest structuring artifact of a document (availability flag). */
export function fetchLatestStructuredExtraction(documentId: number, signal?: AbortSignal) {
  return apiRequest<LatestStructuredExtractionResponse>(
    `/documents/${documentId}/structured-extractions/latest`,
    { signal },
  );
}

/** Upload a PDF for an existing paper (multipart form, `file` field). */
export function uploadPaperDocument(paperId: number, file: File, signal?: AbortSignal) {
  const formData = new FormData();
  formData.append('file', file);
  return apiRequest<DocumentRecord>(`/papers/${paperId}/documents`, {
    method: 'POST',
    body: formData,
    signal,
  });
}
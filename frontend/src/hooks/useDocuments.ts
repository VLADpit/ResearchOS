import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  fetchLatestExtraction,
  fetchLatestStructuredExtraction,
  fetchOpenAccessDocument,
  fetchPaperDocuments,
  reprocessDocument,
  uploadPaperDocument,
} from '../api/documents';
import { fetchOpenAccessCandidates } from '../api/openaccess';
import { fetchTranslationRuns } from '../api/translations';
import type { DocumentRecord } from '../types/api';

export const documentKeys = {
  byPaper: (paperId: number) => ['documents', 'paper', paperId] as const,
  latestExtraction: (documentId: number) => ['documents', 'extraction', documentId] as const,
  latestStructured: (documentId: number) => ['documents', 'structured', documentId] as const,
  translationRuns: (documentId: number, artifactId: number) =>
    ['documents', 'translations', documentId, artifactId] as const,
  openAccess: (paperId: number) => ['open-access', 'paper', paperId] as const,
};

const POLL_INTERVAL_MS = 5_000;

const ACTIVE_DOCUMENT_STATUSES: ReadonlySet<DocumentRecord['status']> = new Set([
  'uploaded',
  'pending',
  'processing',
]);

/** True while a worker may still change the document's state. */
export function isDocumentActive(status: DocumentRecord['status']): boolean {
  return ACTIVE_DOCUMENT_STATUSES.has(status);
}

/** Documents attached to a paper; polls while any document is worker-active. */
export function usePaperDocuments(paperId: number) {
  return useQuery({
    queryKey: documentKeys.byPaper(paperId),
    queryFn: ({ signal }) => fetchPaperDocuments(paperId, 1, 20, signal),
    enabled: Number.isInteger(paperId) && paperId > 0,
    refetchInterval: (query) => {
      const data = query.state.data;
      if (data && data.items.some((item) => isDocumentActive(item.status))) {
        return POLL_INTERVAL_MS;
      }
      return false;
    },
  });
}

/**
 * Latest successful extraction result of one document.
 * Polls while the document is worker-active.
 */
export function useLatestExtraction(documentId: number, documentStatus?: DocumentRecord['status']) {
  return useQuery({
    queryKey: documentKeys.latestExtraction(documentId),
    queryFn: ({ signal }) => fetchLatestExtraction(documentId, signal),
    enabled: Number.isInteger(documentId) && documentId > 0,
    refetchInterval: documentStatus !== undefined && isDocumentActive(documentStatus)
      ? POLL_INTERVAL_MS
      : false,
  });
}

/** Latest structuring artifact of one document. Polls while worker-active. */
export function useLatestStructuredExtraction(
  documentId: number,
  documentStatus?: DocumentRecord['status'],
) {
  return useQuery({
    queryKey: documentKeys.latestStructured(documentId),
    queryFn: ({ signal }) => fetchLatestStructuredExtraction(documentId, signal),
    enabled: Number.isInteger(documentId) && documentId > 0,
    refetchInterval: documentStatus !== undefined && isDocumentActive(documentStatus)
      ? POLL_INTERVAL_MS
      : false,
  });
}

/**
 * Translation run history of the latest structured artifact.
 * Polls while the newest run is still pending/processing.
 */
export function useTranslationRuns(documentId: number, artifactId: number | null) {
  return useQuery({
    queryKey: documentKeys.translationRuns(documentId, artifactId ?? -1),
    queryFn: ({ signal }) => fetchTranslationRuns(documentId, artifactId as number, signal),
    enabled: artifactId !== null,
    refetchInterval: (query) => {
      const data = query.state.data;
      if (data && data.items.length > 0) {
        const newest = data.items[0];
        if (newest.status === 'pending' || newest.status === 'processing') {
          return POLL_INTERVAL_MS;
        }
      }
      return false;
    },
  });
}

/** PDF upload for a paper; refreshes the document list on success. */
export function useUploadDocument(paperId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (file: File) => uploadPaperDocument(paperId, file),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: documentKeys.byPaper(paperId) });
    },
  });
}

/** Requeue a failed document; refreshes lists so polling resumes. */
export function useReprocessDocument(paperId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (documentId: number) => reprocessDocument(documentId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: documentKeys.byPaper(paperId) });
    },
  });
}

/**
 * Open Access PDF discovery for one paper. Disabled by default: the search
 * only runs on the explicit "Найти PDF" user action via ``refetch()``, so no
 * acquisition-related request fires on page open.
 */
export function useOpenAccessDiscovery(paperId: number) {
  return useQuery({
    queryKey: documentKeys.openAccess(paperId),
    queryFn: ({ signal }) => fetchOpenAccessCandidates(paperId, signal),
    enabled: false,
  });
}

/** Fetch a discovered OA PDF; refreshes the document list on success. */
export function useFetchOpenAccessDocument(paperId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (url: string) => fetchOpenAccessDocument(paperId, url),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: documentKeys.byPaper(paperId) });
    },
  });
}
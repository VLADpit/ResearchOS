import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  enqueueTranslation,
  fetchTranslationRun,
  fetchTranslationRuns,
  fetchTranslationSegments,
} from '../api/translations';
import { fetchDocument, fetchLatestStructuredExtraction } from '../api/documents';
import { documentKeys } from './useDocuments';
import type { TranslatedSegment, TranslationRun, TranslationRunStatus } from '../types/api';

const READER_POLL_INTERVAL_MS = 4_000;

export const readerKeys = {
  document: (documentId: number) => ['documents', 'record', documentId] as const,
  translationRun: (documentId: number, runId: number) =>
    ['documents', 'translation-run', documentId, runId] as const,
  allSegments: (documentId: number, runId: number) =>
    ['documents', 'segments-all', documentId, runId] as const,
};

/** One document record (status + stage + origin provenance). */
export function useReaderDocument(documentId: number) {
  return useQuery({
    queryKey: readerKeys.document(documentId),
    queryFn: ({ signal }) => fetchDocument(documentId, signal),
    enabled: Number.isInteger(documentId) && documentId > 0,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === 'uploaded' || status === 'pending' || status === 'processing'
        ? READER_POLL_INTERVAL_MS
        : false;
    },
  });
}

/** Latest structured artifact of the document (reader content source). */
export function useReaderStructured(documentId: number) {
  return useQuery({
    queryKey: documentKeys.latestStructured(documentId),
    queryFn: ({ signal }) => fetchLatestStructuredExtraction(documentId, signal),
    enabled: Number.isInteger(documentId) && documentId > 0,
  });
}

/** Translation runs of one artifact; polls while a run is active. */
export function useReaderTranslationRuns(documentId: number, artifactId: number | null) {
  return useQuery({
    queryKey: documentKeys.translationRuns(documentId, artifactId ?? -1),
    queryFn: ({ signal }) => fetchTranslationRuns(documentId, artifactId as number, signal),
    enabled: artifactId !== null,
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const active = items.some((run) => run.status === 'pending' || run.status === 'processing');
      return active ? READER_POLL_INTERVAL_MS : false;
    },
  });
}

/**
 * All translated segments of one run (Task 07.7.2). Handles API pagination:
 * pages are fetched sequentially (per_page=100) until the declared total is
 * collected, so long articles never lose segments.
 *
 * Progressive rendering: while the run is still `pending` or `processing`,
 * the segment query keeps polling, so already translated segments render
 * without waiting for `completed`. When the run flips to a terminal status,
 * the final full segment set is fetched once more (the last polled snapshot
 * can be one poll behind the completion).
 */
export function useAllTranslationSegments(documentId: number, run: TranslationRun | null) {
  const queryClient = useQueryClient();
  const runId = run?.id ?? null;
  const status = run?.status ?? null;

  const segmentsQuery = useQuery({
    queryKey: readerKeys.allSegments(documentId, runId ?? -1),
    queryFn: async ({ signal }) => {
      const collected: TranslatedSegment[] = [];
      let page = 1;
      // Bounded pagination loop; the backend caps per_page at 100.
      for (let guard = 0; guard < 200; guard += 1) {
        const batch = await fetchTranslationSegments(
          documentId,
          runId as number,
          page,
          100,
          signal,
        );
        collected.push(...batch.items);
        if (collected.length >= batch.total || batch.items.length === 0) break;
        page += 1;
      }
      return collected;
    },
    enabled: runId !== null,
    refetchInterval:
      status === 'pending' || status === 'processing' ? READER_POLL_INTERVAL_MS : false,
  });

  // Final refresh on the active -> completed transition: invalidation runs
  // exactly once per transition, never on every render.
  const previousStatus = useRef<TranslationRunStatus | null>(null);
  useEffect(() => {
    if (
      previousStatus.current !== null &&
      previousStatus.current !== 'completed' &&
      status === 'completed' &&
      runId !== null
    ) {
      void queryClient.invalidateQueries({ queryKey: readerKeys.allSegments(documentId, runId) });
    }
    previousStatus.current = status;
  }, [status, runId, documentId, queryClient]);

  return segmentsQuery;
}

/**
 * Enqueue a translation run for one artifact. Never fires automatically:
 * the backend deduplicates active runs (created=false reuses the existing
 * one), and a terminal failed run is only retried by an explicit user action.
 */
export function useEnqueueTranslation(documentId: number, artifactId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => enqueueTranslation(documentId, artifactId),
    onSuccess: (result) => {
      queryClient.setQueryData(readerKeys.translationRun(documentId, result.run.id), result.run);
      void queryClient.invalidateQueries({
        queryKey: documentKeys.translationRuns(documentId, artifactId),
      });
    },
  });
}

/** Status of one translation run (progress polling for the reader). */
export function useReaderTranslationRun(documentId: number, runId: number | null) {
  return useQuery({
    queryKey: readerKeys.translationRun(documentId, runId ?? -1),
    queryFn: ({ signal }) => fetchTranslationRun(documentId, runId as number, signal),
    enabled: runId !== null,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === 'pending' || status === 'processing' ? READER_POLL_INTERVAL_MS : false;
    },
  });
}
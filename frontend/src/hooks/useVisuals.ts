import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import {
  enqueueVisualRun,
  fetchVisualAssetContent,
  fetchVisualRunAssets,
  fetchVisualRuns,
  type VisualRunKind,
} from '../api/visuals';

const VISUAL_POLL_INTERVAL_MS = 4_000;

export const visualKeys = {
  runs: (documentId: number) => ['documents', 'visual-runs', documentId] as const,
  runAssets: (documentId: number, runId: number, page: number, perPage: number) =>
    ['documents', 'visual-run-assets', documentId, runId, page, perPage] as const,
};

/**
 * Visual run history of one document; polls while any run is still
 * pending/processing (same pattern as the translation status polling).
 */
export function useVisualRuns(documentId: number) {
  return useQuery({
    queryKey: visualKeys.runs(documentId),
    queryFn: ({ signal }) => fetchVisualRuns(documentId, signal),
    enabled: Number.isInteger(documentId) && documentId > 0,
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const active = items.some((run) => run.status === 'pending' || run.status === 'processing');
      return active ? VISUAL_POLL_INTERVAL_MS : false;
    },
  });
}

/** One page of a run's assets (the gallery keeps its own page state). */
export function useVisualRunAssets(
  documentId: number,
  runId: number | null,
  page: number,
  perPage = 20,
) {
  return useQuery({
    queryKey: visualKeys.runAssets(documentId, runId ?? -1, page, perPage),
    queryFn: ({ signal }) => fetchVisualRunAssets(documentId, runId as number, page, perPage, signal),
    enabled: runId !== null,
  });
}

/**
 * Enqueue one visual run of a method over one source extraction. Never fires
 * automatically: the backend dedupes active runs per method (§4.1), and a
 * terminal failed run is only retried by an explicit user action.
 */
export function useEnqueueVisualRun(
  documentId: number,
  extractionId: number | null,
  kind: VisualRunKind,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => enqueueVisualRun(documentId, extractionId as number, kind),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: visualKeys.runs(documentId) });
    },
  });
}

interface VisualAssetUrlState {
  url: string | null;
  error: Error | null;
  loaded: boolean;
}

/**
 * Load one asset's stored bytes and expose them as a `blob:` object URL.
 * Blob URLs (rather than a direct cross-origin `<img src>`) keep the
 * packaged Tauri WebView working with the minimal CSP. The URL is revoked
 * whenever the asset changes or the component unmounts.
 */
export function useVisualAssetUrl(documentId: number, assetId: number | null) {
  const [state, setState] = useState<VisualAssetUrlState>({
    url: null,
    error: null,
    loaded: assetId !== null,
  });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (assetId === null) {
      setState({ url: null, error: null, loaded: true });
      return;
    }
    const controller = new AbortController();
    let cancelled = false;
    let objectUrl: string | null = null;
    setState({ url: null, error: null, loaded: false });
    fetchVisualAssetContent(documentId, assetId, controller.signal)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setState({ url: objectUrl, error: null, loaded: true });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        if (error instanceof DOMException && error.name === 'AbortError') return;
        setState({
          url: null,
          error: error instanceof Error ? error : new Error('Не удалось загрузить изображение.'),
          loaded: true,
        });
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (objectUrl !== null) URL.revokeObjectURL(objectUrl);
    };
  }, [documentId, assetId, attempt]);

  return { ...state, retry: () => setAttempt((value) => value + 1) };
}
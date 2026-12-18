import { ApiError, apiFetch, apiRequest } from './client';
import type {
  VisualAssetListResponse,
  VisualEnqueueResponse,
  VisualRunListResponse,
} from '../types/api';

/** The two visual extraction methods with their enqueue path segments. */
export type VisualRunKind = 'embedded_raster' | 'rendered_region';

const ENQUEUE_PATHS: Readonly<Record<VisualRunKind, string>> = {
  embedded_raster: 'embedded-raster',
  rendered_region: 'rendered-region',
};

/** Visual run history of one document (newest first, both methods together). */
export function fetchVisualRuns(documentId: number, signal?: AbortSignal) {
  return apiRequest<VisualRunListResponse>(`/documents/${documentId}/visual-runs`, { signal });
}

/** Enqueue one visual run of the given kind over one source extraction (202/200). */
export function enqueueVisualRun(
  documentId: number,
  extractionId: number,
  kind: VisualRunKind,
  signal?: AbortSignal,
) {
  return apiRequest<VisualEnqueueResponse>(
    `/documents/${documentId}/extractions/${extractionId}/visual-runs/${ENQUEUE_PATHS[kind]}`,
    { method: 'POST', signal },
  );
}

/** One page of a run's assets in the deterministic reading order (page, ordinal). */
export function fetchVisualRunAssets(
  documentId: number,
  runId: number,
  page = 1,
  perPage = 20,
  signal?: AbortSignal,
) {
  return apiRequest<VisualAssetListResponse>(
    `/documents/${documentId}/visual-runs/${runId}/assets?page=${page}&per_page=${perPage}`,
    { signal },
  );
}

/**
 * Fetch the stored bytes of one visual asset as a Blob. The bytes are
 * rendered through `blob:` object URLs instead of a cross-origin `<img src>`:
 * this keeps the packaged Tauri WebView working with the minimal CSP
 * (`img-src 'self' data: blob:`) regardless of the backend origin.
 * `apiFetch` propagates the per-run token, so the endpoint stays usable in
 * packaged builds where every `/api/` request is token-gated (Task 07.6.2).
 */
export async function fetchVisualAssetContent(
  documentId: number,
  assetId: number,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await apiFetch(`/documents/${documentId}/visual-assets/${assetId}/content`, {
    signal,
  });
  if (!response.ok) {
    throw new ApiError(
      response.status,
      `Не удалось загрузить изображение (HTTP ${response.status}).`,
    );
  }
  return response.blob();
}
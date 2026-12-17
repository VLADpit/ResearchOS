import type {
  VisualAsset,
  VisualAssetType,
  VisualExtractionRunStatus,
  VisualRun,
} from '../../types/api';

/**
 * Pure display helpers of the Reader visual integration (Task 07.4-V7).
 * Runs are classified strictly by their frozen extractor identity — never by
 * guessing from asset content — and unrecognised extractors stay unclassified.
 */

/** Frozen extractor identities of the implemented methods (V2 / V3). */
export const V2_EXTRACTOR_NAME = 'pypdf-embedded';
export const V3_EXTRACTOR_NAME = 'pdfplumber-regions';

/** The two visual extraction methods the Reader can launch separately. */
export type VisualRunKind = 'embedded_raster' | 'rendered_region';

export const VISUAL_RUN_KINDS: readonly VisualRunKind[] = ['embedded_raster', 'rendered_region'];

export const VISUAL_KIND_LABELS: Readonly<Record<VisualRunKind, string>> = {
  embedded_raster: 'Встроенные изображения (V2)',
  rendered_region: 'Изображённые области (V3)',
};

export const VISUAL_EXTRACT_LABELS: Readonly<Record<VisualRunKind, string>> = {
  embedded_raster: 'Извлечь встроенные изображения',
  rendered_region: 'Извлечь области PDF',
};

export const VISUAL_RUN_STATUS_LABELS: Readonly<Record<VisualExtractionRunStatus, string>> = {
  pending: 'в очереди',
  processing: 'выполняется',
  completed: 'завершено',
  failed: 'завершилось с ошибкой',
};

export const VISUAL_ASSET_TYPE_LABELS: Readonly<Record<VisualAssetType, string>> = {
  figure: 'Рисунок',
  plot: 'График',
  chart: 'Диаграмма',
  diagram: 'Схема',
  photograph: 'Фотография',
  table: 'Таблица',
  equation_image: 'Формула',
  unknown: 'Тип не определён',
};

/** Classify a run by its extractor identity; unknown extractors map to null. */
export function visualRunKind(run: VisualRun): VisualRunKind | null {
  if (run.extractor_name === V2_EXTRACTOR_NAME) return 'embedded_raster';
  if (run.extractor_name === V3_EXTRACTOR_NAME) return 'rendered_region';
  return null;
}

/** Aggregated run state of one method for the Reader gallery section. */
export interface VisualKindState {
  hasAnyRun: boolean;
  /** Newest pending/processing run of this method (null when idle). */
  activeRun: VisualRun | null;
  /** Newest completed run — the gallery source; null when none finished. */
  latestCompleted: VisualRun | null;
  /** Newest failed run (only used for the retry offer). */
  latestFailed: VisualRun | null;
}

/**
 * Select the display state of one method from the newest-first run history.
 * Runs of unknown extractor identity are never attributed to V2/V3.
 */
export function selectVisualKindState(runs: VisualRun[], kind: VisualRunKind): VisualKindState {
  const scoped = runs.filter((run) => visualRunKind(run) === kind);
  const activeRun =
    scoped.find((run) => run.status === 'pending' || run.status === 'processing') ?? null;
  const latestCompleted = scoped.find((run) => run.status === 'completed') ?? null;
  const latestFailed = scoped.find((run) => run.status === 'failed') ?? null;
  return { hasAnyRun: scoped.length > 0, activeRun, latestCompleted, latestFailed };
}

/** Human-facing label of one asset type (unknown stays honestly unknown). */
export function assetTypeLabel(asset: VisualAsset): string {
  return VISUAL_ASSET_TYPE_LABELS[asset.asset_type] ?? 'Тип не определён';
}
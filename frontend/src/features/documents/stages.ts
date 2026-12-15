import type { DocumentProcessingStage, DocumentRecord } from '../../types/api';

/** Human-facing labels of the pipeline stages (honest, no fake progress). */
export const STAGE_LABELS: Readonly<Record<DocumentProcessingStage, string>> = {
  queued: 'В очереди',
  downloading: 'Загрузка PDF',
  extracting: 'Извлечение текста',
  structuring: 'Структурирование',
  completed: 'Завершено',
  failed: 'Ошибка',
};

/** Ordered pipeline stages used for the confirmed-progress indicator. */
export const PIPELINE_STAGES: readonly DocumentProcessingStage[] = [
  'queued',
  'extracting',
  'structuring',
  'completed',
];

/** Russian display text of the backend processing error codes. */
export const ERROR_CODE_LABELS: Readonly<Record<string, string>> = {
  storage_object_missing: 'Файл документа отсутствует в хранилище.',
  storage_checksum_mismatch: 'Файл документа не прошёл проверку целостности.',
  storage_error: 'Ошибка хранилища документов.',
  pdf_invalid: 'Файл не является корректным PDF.',
  pdf_encrypted: 'PDF зашифрован; обработка невозможна.',
  pdf_read_failed: 'Не удалось разобрать структуру PDF.',
  pdf_extraction_failed: 'Ошибка извлечения текста из PDF.',
  extraction_unexpected: 'Непредвиденная ошибка извлечения текста.',
  structuring_failed: 'Ошибка структурирования документа.',
  processing_interrupted: 'Обработка была прервана (перезапуск сервера).',
};

/** Friendly error text; unknown codes fall back to the raw code. */
export function errorCodeLabel(code: string | null | undefined): string | null {
  if (!code) return null;
  return ERROR_CODE_LABELS[code] ?? `Ошибка обработки (${code}).`;
}

/** Effective stage of a document: the persisted stage, or a status-derived one. */
export function effectiveStage(doc: DocumentRecord): DocumentProcessingStage | null {
  if (doc.processing_stage) return doc.processing_stage;
  // Rows created before stage tracking existed: derive from status only.
  if (doc.status === 'pending') return 'queued';
  if (doc.status === 'completed') return 'completed';
  if (doc.status === 'failed') return 'failed';
  return null;
}

/**
 * Confirmed stage progress: the share of pipeline stages that are definitely
 * finished. Long-running stages report indeterminate progress (the current
 * stage name) instead of fabricated percentages.
 */
export function stageProgress(doc: DocumentRecord): {
  completedStages: number;
  totalStages: number;
  indeterminate: boolean;
} {
  const stage = effectiveStage(doc);
  if (stage === null) return { completedStages: 0, totalStages: PIPELINE_STAGES.length, indeterminate: false };
  const index = PIPELINE_STAGES.indexOf(stage);
  if (index < 0) {
    // ``failed`` (or ``downloading``): confirmed work stops here.
    return {
      completedStages: Math.max(0, PIPELINE_STAGES.indexOf('queued')),
      totalStages: PIPELINE_STAGES.length,
      indeterminate: false,
    };
  }
  const done = doc.status === 'processing' || doc.status === 'pending' ? index : index + 1;
  return {
    completedStages: Math.min(done, PIPELINE_STAGES.length),
    totalStages: PIPELINE_STAGES.length,
    indeterminate: doc.status === 'processing' && stage !== 'completed',
  };
}
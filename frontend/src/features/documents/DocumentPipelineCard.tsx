import { Link } from 'react-router-dom';
import { Spinner } from '../../components/Spinner';
import { ErrorMessage } from '../../components/ErrorMessage';
import { StatusBadge } from '../../components/StatusBadge';
import {
  useLatestExtraction,
  useLatestStructuredExtraction,
  useReprocessDocument,
  useTranslationRuns,
} from '../../hooks/useDocuments';
import { formatDateTime, formatFileSize } from '../../lib/format';
import type { DocumentRecord } from '../../types/api';
import { STAGE_LABELS, effectiveStage, errorCodeLabel, stageProgress } from './stages';

interface DocumentPipelineCardProps {
  document: DocumentRecord;
}

/**
 * Per-document processing pipeline card: honest stage progress driven by the
 * backend ``processing_stage``, per-step artifact states, user-friendly error
 * codes, reprocessing after recoverable failures and a reader link once the
 * structured text is ready. No state is simulated: when an API reports no
 * data, the UI says so.
 */
export function DocumentPipelineCard({ document: doc }: DocumentPipelineCardProps) {
  const extraction = useLatestExtraction(doc.id, doc.status);
  const structured = useLatestStructuredExtraction(doc.id, doc.status);
  const artifactId = structured.data?.available ? structured.data.extraction?.id ?? null : null;
  const runs = useTranslationRuns(doc.id, artifactId);
  const reprocess = useReprocessDocument(doc.paper_id);

  const stage = effectiveStage(doc);
  const progress = stageProgress(doc);
  const queued = doc.status === 'pending' || doc.status === 'uploaded';
  const readerReady = doc.status === 'completed' && structured.data?.available === true;
  const errorText = doc.status === 'failed' ? errorCodeLabel(doc.error_code) : null;

  return (
    <article className="document-card">
      <div className="document-card__header">
        <div>
          <h4 className="document-card__filename" title={doc.original_filename}>
            {doc.original_filename}
          </h4>
          <p className="document-card__meta">
            {formatFileSize(doc.file_size_bytes)} · загружен {formatDateTime(doc.created_at)}
            {doc.origin === 'open_access' ? ' · Open Access PDF' : ''}
            {doc.source_url ? (
              <>
                {' · источник: '}
                <span title={doc.source_url}>{doc.source_url}</span>
              </>
            ) : null}
          </p>
        </div>
        <StatusBadge status={doc.status} />
      </div>

      {queued ? (
        <p className="document-card__stage document-card__stage--queued" role="status">
          Ожидает в очереди обработки
        </p>
      ) : null}
      {doc.status === 'processing' && stage ? (
        <p className="document-card__stage" role="status">
          Текущий этап: {STAGE_LABELS[stage]}
          {doc.stage_started_at ? ` · с ${formatDateTime(doc.stage_started_at)}` : ''}
        </p>
      ) : null}
      {stage === 'completed' ? (
        <p className="document-card__stage document-card__stage--done">
          Этапы завершены: {progress.completedStages}/{progress.totalStages} · обновлено{' '}
          {formatDateTime(doc.updated_at)}
        </p>
      ) : null}

      {errorText ? (
        <p className="document-card__error" role="alert">
          {errorText}
          {doc.attempts > 1 ? ` (попыток: ${doc.attempts})` : ''}
        </p>
      ) : null}

      <div className="document-card__actions">
        {doc.status === 'failed' ? (
          <button
            type="button"
            className="btn btn--secondary btn--small"
            disabled={reprocess.isPending}
            onClick={() => reprocess.mutate(doc.id)}
          >
            {reprocess.isPending ? 'Повторный запуск…' : 'Повторить обработку'}
          </button>
        ) : null}
        {reprocess.isError ? <ErrorMessage error={reprocess.error} /> : null}
        {readerReady ? (
          <Link
            to={`/papers/${doc.paper_id}/documents/${doc.id}/reader`}
            className="btn btn--primary btn--small"
          >
            Открыть читалку
          </Link>
        ) : null}
      </div>

      <div className="document-card__pipeline">
        <section className="pipeline-step" aria-label="Извлечение текста">
          <header className="pipeline-step__header">
            <span className="pipeline-step__name">Извлечение текста</span>
            {extraction.isFetching ? <Spinner label="" /> : null}
          </header>
          {extraction.isError ? (
            <ErrorMessage error={extraction.error} onRetry={() => void extraction.refetch()} />
          ) : extraction.data?.available && extraction.data.extraction ? (
            <p className="pipeline-step__value">
              {extraction.data.extraction.page_count} стр., parser{' '}
              {extraction.data.extraction.parser_name} {extraction.data.extraction.parser_version},{' '}
              {formatDateTime(extraction.data.extraction.run_at)}
            </p>
          ) : extraction.data ? (
            <p className="pipeline-step__value pipeline-step__value--muted">
              Успешных результатов извлечения пока нет.
            </p>
          ) : null}
        </section>

        <section className="pipeline-step" aria-label="Структурирование">
          <header className="pipeline-step__header">
            <span className="pipeline-step__name">Структурирование</span>
            {structured.isFetching ? <Spinner label="" /> : null}
          </header>
          {structured.isError ? (
            <ErrorMessage error={structured.error} onRetry={() => void structured.refetch()} />
          ) : structured.data?.available && structured.data.extraction ? (
            <p className="pipeline-step__value">
              {structured.data.extraction.structurer_name}{' '}
              v{structured.data.extraction.structurer_version},{' '}
              {formatDateTime(structured.data.extraction.created_at)}
            </p>
          ) : structured.data ? (
            <p className="pipeline-step__value pipeline-step__value--muted">
              Артефактов структурирования пока нет.
            </p>
          ) : null}
        </section>

        <section className="pipeline-step" aria-label="Перевод EN→RU">
          <header className="pipeline-step__header">
            <span className="pipeline-step__name">Перевод EN→RU</span>
            {runs.isFetching ? <Spinner label="" /> : null}
          </header>
          {runs.isError ? (
            <ErrorMessage error={runs.error} onRetry={() => void runs.refetch()} />
          ) : artifactId === null ? (
            <p className="pipeline-step__value pipeline-step__value--muted">
              Доступно после структурирования.
            </p>
          ) : runs.data && runs.data.items.length > 0 ? (
            <div className="translation-run">
              <StatusBadge status={runs.data.items[0].status} />
              <span className="translation-run__progress">
                сегменты {runs.data.items[0].translated_count}/{runs.data.items[0].segment_count} ·{' '}
                {runs.data.items[0].model_name} · {formatDateTime(runs.data.items[0].updated_at)}
              </span>
              {runs.data.items[0].error_code ? (
                <span className="translation-run__error">
                  {errorCodeLabel(runs.data.items[0].error_code)}
                </span>
              ) : null}
            </div>
          ) : runs.data ? (
            <p className="pipeline-step__value pipeline-step__value--muted">
              Запуски перевода ещё не выполнялись.
            </p>
          ) : null}
        </section>
      </div>
    </article>
  );
}
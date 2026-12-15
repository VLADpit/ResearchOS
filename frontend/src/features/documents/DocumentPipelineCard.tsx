import { Spinner } from '../../components/Spinner';
import { ErrorMessage } from '../../components/ErrorMessage';
import { StatusBadge } from '../../components/StatusBadge';
import {
  useLatestExtraction,
  useLatestStructuredExtraction,
  useTranslationRuns,
} from '../../hooks/useDocuments';
import { formatDateTime, formatFileSize } from '../../lib/format';
import type { DocumentRecord } from '../../types/api';

interface DocumentPipelineCardProps {
  document: DocumentRecord;
}

/**
 * Per-document processing pipeline card: document status plus the latest
 * extraction, structuring and translation states reported by the backend.
 * No state is simulated: when an API reports no data, the UI says so.
 */
export function DocumentPipelineCard({ document: doc }: DocumentPipelineCardProps) {
  const extraction = useLatestExtraction(doc.id, doc.status);
  const structured = useLatestStructuredExtraction(doc.id, doc.status);
  const artifactId = structured.data?.available ? structured.data.extraction?.id ?? null : null;
  const runs = useTranslationRuns(doc.id, artifactId);

  return (
    <article className="document-card">
      <div className="document-card__header">
        <div>
          <h4 className="document-card__filename" title={doc.original_filename}>
            {doc.original_filename}
          </h4>
          <p className="document-card__meta">
            {formatFileSize(doc.file_size_bytes)} · загружен {formatDateTime(doc.created_at)}
          </p>
        </div>
        <StatusBadge status={doc.status} />
      </div>

      {doc.status === 'failed' && doc.error_code ? (
        <p className="document-card__error">Код ошибки: {doc.error_code}</p>
      ) : null}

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
                  Код ошибки: {runs.data.items[0].error_code}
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
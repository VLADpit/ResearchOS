import { Link, useParams } from 'react-router-dom';
import { Breadcrumbs } from '../components/Breadcrumbs';
import { EmptyState } from '../components/EmptyState';
import { ErrorMessage } from '../components/ErrorMessage';
import { Spinner } from '../components/Spinner';
import { DocumentPipelineCard } from '../features/documents/DocumentPipelineCard';
import { UploadPdfForm } from '../features/documents/UploadPdfForm';
import { OaAcquisitionPanel } from '../features/openaccess/OaAcquisitionPanel';
import { LibraryStateControls } from '../features/papers/LibraryStateControls';
import { formatAuthors, paperSourceLabel } from '../features/papers/paperFormat';
import { useLibraryState } from '../hooks/useLibraryState';
import { usePaper } from '../hooks/usePapers';
import { usePaperDocuments } from '../hooks/useDocuments';
import { formatDate } from '../lib/format';

function parsePaperId(raw: string | undefined): number | null {
  if (!raw || !/^\d+$/.test(raw)) {
    return null;
  }
  const value = Number(raw);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

/** Paper Detail: metadata, attached documents and the processing pipeline. */
export function PaperDetailPage() {
  const { paperId: rawId } = useParams<{ paperId: string }>();
  const paperId = parsePaperId(rawId);
  const paper = usePaper(paperId ?? -1);
  const documents = usePaperDocuments(paperId ?? -1);
  const libraryState = useLibraryState(paperId);

  if (paperId === null) {
    return (
      <div className="page">
        <EmptyState
          title="Некорректный идентификатор статьи"
          action={
            <Link to="/" className="btn btn--primary">
              В библиотеку
            </Link>
          }
        />
      </div>
    );
  }

  return (
    <div className="page">
      <Breadcrumbs
        items={[
          { label: 'Библиотека', to: '/' },
          { label: paper.data?.title ?? `Статья #${paperId}` },
        ]}
      />

      {paper.isPending ? <Spinner /> : null}
      {paper.isError ? (
        <>
          <ErrorMessage error={paper.error} onRetry={() => void paper.refetch()} />
          <Link to="/" className="btn btn--secondary">
            ← Вернуться в библиотеку
          </Link>
        </>
      ) : null}

      {paper.data ? (
        <article className="paper-detail">
          <header className="paper-detail__header">
            <h1 className="paper-detail__title">{paper.data.title}</h1>
            <p className="paper-detail__authors">{formatAuthors(paper.data.authors)}</p>
            <dl className="paper-detail__meta">
              <div>
                <dt>Год</dt>
                <dd>{paper.data.publication_year ?? '—'}</dd>
              </div>
              <div>
                <dt>Дата публикации</dt>
                <dd>{formatDate(paper.data.publication_date)}</dd>
              </div>
              <div>
                <dt>DOI</dt>
                <dd>
                  {paper.data.doi ? (
                    <a
                      href={`https://doi.org/${paper.data.doi}`}
                      target="_blank"
                      rel="noreferrer"
                    >
                      {paper.data.doi}
                    </a>
                  ) : (
                    '—'
                  )}
                </dd>
              </div>
              <div>
                <dt>Источник</dt>
                <dd>{paperSourceLabel(paper.data)}</dd>
              </div>
            </dl>
            <div className="paper-detail__actions">
              <LibraryStateControls
                paperId={paperId}
                state={libraryState.data ?? null}
                variant="default"
              />
            </div>
          </header>
          {paper.data.abstract ? (
            <section className="paper-detail__abstract">
              <h2>Аннотация</h2>
              <p>{paper.data.abstract}</p>
            </section>
          ) : null}
        </article>
      ) : null}

      <section className="documents-section" aria-label="Документы статьи">
        <header className="documents-section__header">
          <h2>Документы</h2>
        </header>
        <OaAcquisitionPanel
          paperId={paperId}
          hasDocuments={(documents.data?.items.length ?? 0) > 0}
        />
        <UploadPdfForm paperId={paperId} />

        {documents.isPending ? <Spinner label="Загрузка документов…" /> : null}
        {documents.isError ? (
          <ErrorMessage error={documents.error} onRetry={() => void documents.refetch()} />
        ) : null}
        {documents.data ? (
          documents.data.items.length === 0 ? (
            <EmptyState
              title="Документов пока нет"
              description="Загрузите PDF статьи, чтобы запустить обработку."
            />
          ) : (
            <div className="document-list">
              {documents.data.items.map((doc) => (
                <DocumentPipelineCard key={doc.id} document={doc} />
              ))}
            </div>
          )
        ) : null}
      </section>
    </div>
  );
}
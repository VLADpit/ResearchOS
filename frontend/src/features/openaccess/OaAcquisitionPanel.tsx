import { useState } from 'react';
import { ErrorMessage } from '../../components/ErrorMessage';
import { Spinner } from '../../components/Spinner';
import { useFetchOpenAccessDocument, useOpenAccessDiscovery } from '../../hooks/useDocuments';

interface OaAcquisitionPanelProps {
  paperId: number;
  hasDocuments: boolean;
}

/**
 * Open Access PDF acquisition panel: an explicit "Найти PDF" action, the
 * discovered public OA locations and one-click download of a chosen
 * candidate. Nothing is fetched automatically; closed-only papers get a
 * clear warning instead of a paywall workaround.
 */
export function OaAcquisitionPanel({ paperId, hasDocuments }: OaAcquisitionPanelProps) {
  const [searched, setSearched] = useState(false);
  const discovery = useOpenAccessDiscovery(paperId);
  const fetchDocument = useFetchOpenAccessDocument(paperId);

  // Only query once the user explicitly asks; the hook stays enabled but the
  // component keeps the result hidden until the first search.
  const showResults = searched || discovery.isFetched;

  return (
    <div className="oa-panel">
      <button
        type="button"
        className="btn btn--secondary"
        onClick={() => {
          setSearched(true);
          void discovery.refetch();
        }}
        disabled={discovery.isFetching && !discovery.isError}
      >
        Найти доступный PDF (Open Access)
      </button>

      {discovery.isFetching && !showResults ? <Spinner label="" /> : null}
      {discovery.isError ? (
        <ErrorMessage error={discovery.error} onRetry={() => void discovery.refetch()} />
      ) : null}

      {showResults && discovery.data ? (
        discovery.data.available ? (
          <ul className="oa-panel__candidates" aria-label="Доступные PDF">
            {discovery.data.candidates.map((candidate) => (
              <li key={candidate.url} className="oa-panel__candidate">
                <span className="oa-panel__candidate-url" title={candidate.url}>
                  {candidate.url}
                </span>
                <button
                  type="button"
                  className="btn btn--primary btn--small"
                  disabled={fetchDocument.isPending}
                  onClick={() => fetchDocument.mutate(candidate.url)}
                >
                  {fetchDocument.isPending ? 'Скачивание…' : 'Скачать'}
                </button>
              </li>
            ))}
          </ul>
        ) : discovery.data.closed_only ? (
          <p className="oa-panel__warning" role="status">
            Статья доступна только по закрытым ссылкам: издатель не публикует
            открытый PDF. Загрузите файл вручную, если у вас есть доступ.
          </p>
        ) : (
          <p className="oa-panel__empty" role="status">
            Открытые PDF-локации для этой статьи не найдены. Загрузите PDF вручную.
          </p>
        )
      ) : null}

      {fetchDocument.isError ? (
        <ErrorMessage error={fetchDocument.error} onRetry={() => undefined} />
      ) : null}
      {fetchDocument.isSuccess ? (
        <p className="oa-panel__success" role="status">
          PDF скачан и поставлен в очередь обработки.
        </p>
      ) : null}
      {hasDocuments ? null : (
        <p className="oa-panel__hint">Документов пока нет — скачанный PDF появится в списке ниже.</p>
      )}
    </div>
  );
}
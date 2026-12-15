import { useState } from 'react';
import { Link } from 'react-router-dom';
import { EmptyState } from '../components/EmptyState';
import { ErrorMessage } from '../components/ErrorMessage';
import { Pagination } from '../components/Pagination';
import { Spinner } from '../components/Spinner';
import { PaperCard } from '../features/papers/PaperCard';
import { usePapers } from '../hooks/usePapers';

/** Research Library: the locally persisted paper collection. */
export function LibraryPage() {
  const [page, setPage] = useState(1);
  const papers = usePapers(page);

  return (
    <div className="page">
      <header className="page__header">
        <div>
          <h1 className="page__title">Библиотека исследований</h1>
          <p className="page__subtitle">
            Сохранённые статьи, обнаруженные через Paper Discovery.
          </p>
        </div>
        <Link to="/search" className="btn btn--primary">
          Найти статьи
        </Link>
      </header>

      {papers.isPending ? <Spinner /> : null}
      {papers.isError ? (
        <ErrorMessage error={papers.error} onRetry={() => void papers.refetch()} />
      ) : null}
      {papers.data ? (
        papers.data.items.length === 0 ? (
          <EmptyState
            title="Библиотека пуста"
            description="Найдите статьи через Paper Discovery — результаты поиска сохраняются автоматически."
            action={
              <Link to="/search" className="btn btn--primary">
                Перейти к поиску
              </Link>
            }
          />
        ) : (
          <>
            <p className="page__count">Всего статей: {papers.data.total}</p>
            <div className="paper-list">
              {papers.data.items.map((paper) => (
                <PaperCard key={paper.id} paper={paper} />
              ))}
            </div>
            <Pagination
              page={papers.data.page}
              perPage={papers.data.per_page}
              total={papers.data.total}
              onPageChange={setPage}
            />
          </>
        )
      ) : null}
    </div>
  );
}
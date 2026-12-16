import { useState } from 'react';
import { Link } from 'react-router-dom';
import { EmptyState } from '../components/EmptyState';
import { ErrorMessage } from '../components/ErrorMessage';
import { Pagination } from '../components/Pagination';
import { Spinner } from '../components/Spinner';
import { PaperCard } from '../features/papers/PaperCard';
import { useLibraryStates } from '../hooks/useLibraryState';
import { usePapers } from '../hooks/usePapers';
import type { ReadStatus } from '../types/api';

/** Research Library: the locally persisted paper collection. */
export function LibraryPage() {
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<'all' | ReadStatus | 'favorite'>('all');
  const papers = usePapers(page);

  const ids = papers.data?.items.map((paper) => paper.id) ?? [];
  const stateQueries = useLibraryStates(ids);
  const libraryStateById = Object.fromEntries(
    ids.map((id, index) => [id, stateQueries[index].data ?? null]),
  );
  const statesLoading = stateQueries.some((query) => query.isPending);
  const statesError = stateQueries.find((query) => query.error);

  const filteredItems = (papers.data?.items ?? []).filter((paper) => {
    if (filter === 'all') return true;
    const state = libraryStateById[paper.id];
    const isFavorite = state?.is_favorite ?? false;
    const readStatus = state?.read_status ?? 'unread';
    if (filter === 'favorite') return isFavorite;
    if (filter === 'unread') return readStatus === 'unread';
    return readStatus === filter;
  });

  const saveErrorMessage = statesError
    ? `Не удалось загрузить состояние библиотеки: ${(statesError.error as Error).message}.`
    : null;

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
      {saveErrorMessage ? (
        <ErrorMessage error={new Error(saveErrorMessage)} />
      ) : null}
      {papers.data ? (
        <>
          <div className="library-filters">
            <label className="library-filters__label">Показывать:</label>
            {([
              { value: 'all', label: 'Все статьи' },
              { value: 'favorite', label: 'Избранное' },
              { value: 'unread', label: 'Непрочитанные' },
              { value: 'in_progress', label: 'Читаю' },
              { value: 'read', label: 'Прочитанные' },
            ] as const).map((option) => (
              <button
                key={option.value}
                type="button"
                className={`chip ${filter === option.value ? 'chip--active' : ''}`}
                aria-pressed={filter === option.value}
                onClick={() => setFilter(option.value)}
              >
                {option.label}
              </button>
            ))}
          </div>
          {filteredItems.length === 0 ? (
            <EmptyState
              title={
                filter === 'all'
                  ? 'Библиотека пуста'
                  : 'По фильтру ничего не найдено'
              }
              description={
                filter === 'all'
                  ? 'Найдите статьи через Paper Discovery — результаты поиска сохраняются автоматически.'
                  : 'Попробуйте другой фильтр.'
              }
              action={
                <Link to="/search" className="btn btn--primary">
                  Перейти к поиску
                </Link>
              }
            />
          ) : (
            <>
              <p className="page__count">
                Всего статей: {papers.data.total}
                {filter !== 'all' ? `, показано: ${filteredItems.length}` : ''}
              </p>
              <div className="paper-list">
                {filteredItems.map((paper) => (
                  <PaperCard
                    key={paper.id}
                    paper={paper}
                    libraryState={libraryStateById[paper.id] ?? null}
                  />
                ))}
              </div>
              {statesLoading ? (
                <p className="page__note">Состояние библиотеки загружается…</p>
              ) : null}
              <Pagination
                page={papers.data.page}
                perPage={papers.data.per_page}
                total={papers.data.total}
                onPageChange={setPage}
              />
            </>
          )}
        </>
      ) : null}
    </div>
  );
}
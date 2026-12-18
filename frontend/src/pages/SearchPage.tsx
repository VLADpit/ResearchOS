import { useState, type FormEvent } from 'react';
import { EmptyState } from '../components/EmptyState';
import { ErrorMessage } from '../components/ErrorMessage';
import { Pagination } from '../components/Pagination';
import { PaperCard } from '../features/papers/PaperCard';
import { indexStatesById, useLibraryStates } from '../hooks/useLibraryState';
import { usePaperSearch } from '../hooks/usePapers';
import { useShowToast } from '../hooks/useShowToast';
import type { PaperSearchRequest } from '../types/api';

const PER_PAGE = 20;

/**
 * Paper Search: external discovery via `POST /api/v1/papers/search`.
 * Results are persisted into the local library by the backend (with
 * deduplication, so results already in the library are not duplicated).
 * Pagination re-sends the same query with a different `page`.
 */
export function SearchPage() {
  const [query, setQuery] = useState('');
  const [lastRequest, setLastRequest] = useState<PaperSearchRequest | null>(null);
  const search = usePaperSearch();
  const showToast = useShowToast();

  function runSearch(requestQuery: string, page: number) {
    const request: PaperSearchRequest = { query: requestQuery, page, per_page: PER_PAGE };
    setLastRequest(request);
    void search
      .mutateAsync(request)
      .then((result) => {
        if (result.items.length > 0) {
          // Confirmed save; dedup means results may already have existed.
          showToast('Найденные статьи сохранены в библиотеку', 'success');
        }
      })
      .catch(() => {
        // The inline error panel below already surfaces the failure.
      });
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = query.trim();
    if (trimmed === '') {
      return;
    }
    runSearch(trimmed, 1);
  }

  const paperIds = search.data?.items.map((paper) => paper.id) ?? [];
  const states = useLibraryStates(paperIds);
  const stateById = states.data ? indexStatesById(states.data) : {};
  const statesPending = paperIds.length > 0 && states.isPending;

  return (
    <div className="page">
      <header className="page__header">
        <div>
          <h1 className="page__title">Поиск статей</h1>
          <p className="page__subtitle">
            Поиск во внешних научных источниках. Найденные статьи сохраняются
            в библиотеку (повторные результаты не дублируются).
          </p>
        </div>
      </header>

      <form className="search-form" onSubmit={handleSubmit} role="search">
        <input
          type="search"
          className="search-form__input"
          placeholder="Например: quantum machine learning"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          aria-label="Поисковый запрос"
          required
        />
        <button type="submit" className="btn btn--primary" disabled={search.isPending}>
          {search.isPending ? 'Поиск…' : 'Найти'}
        </button>
      </form>

      {search.isPending ? (
        <p className="search-form__hint" role="status">
          Выполняется поиск во внешних источниках…
        </p>
      ) : null}
      {search.isError ? <ErrorMessage error={search.error} /> : null}
      {search.isSuccess && search.data ? (
        search.data.items.length === 0 ? (
          <EmptyState
            title="Ничего не найдено"
            description="Попробуйте изменить формулировку запроса или использовать более общие термины."
          />
        ) : (
          <>
            <p className="page__count">Найдено: {search.data.total}</p>
            <p className="page__note" role="status">
              Показанные результаты сохранены в локальную библиотеку.
            </p>
            {states.error ? (
              <ErrorMessage error={states.error} onRetry={() => void states.refetch()} />
            ) : null}
            <div className="paper-list">
              {search.data.items.map((paper) => (
                <PaperCard
                  key={paper.id}
                  paper={paper}
                  libraryState={stateById[paper.id] ?? null}
                  statePending={statesPending}
                />
              ))}
            </div>
            <Pagination
              page={search.data.page}
              perPage={search.data.per_page}
              total={search.data.total}
              onPageChange={(nextPage) => {
                if (lastRequest) {
                  runSearch(lastRequest.query, nextPage);
                }
              }}
            />
          </>
        )
      ) : null}
    </div>
  );
}
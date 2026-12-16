import { useState, type FormEvent } from 'react';
import { EmptyState } from '../components/EmptyState';
import { ErrorMessage } from '../components/ErrorMessage';
import { PaperCard } from '../features/papers/PaperCard';
import { usePaperSearch } from '../hooks/usePapers';

/**
 * Paper Search: external discovery via `POST /api/v1/papers/search`.
 * Results are persisted into the local library by the backend.
 */
export function SearchPage() {
  const [query, setQuery] = useState('');
  const search = usePaperSearch();

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = query.trim();
    if (trimmed === '') {
      return;
    }
    search.mutate({ query: trimmed, page: 1, per_page: 20 });
  }

  return (
    <div className="page">
      <header className="page__header">
        <div>
          <h1 className="page__title">Поиск статей</h1>
          <p className="page__subtitle">
            Поиск во внешних научных источниках. Найденные статьи автоматически
            сохраняются в библиотеку.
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
            description="Попробуйте изменить формулировку запроса."
          />
        ) : (
          <>
            <p className="page__count">Найдено: {search.data.total}</p>
            <div className="paper-list">
              {search.data.items.map((paper) => (
                <PaperCard key={paper.id} paper={paper} libraryState={null} />
              ))}
            </div>
          </>
        )
      ) : null}
    </div>
  );
}
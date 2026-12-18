import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';
import { ErrorMessage } from '../components/ErrorMessage';
import { Pagination } from '../components/Pagination';
import { Skeleton } from '../components/Skeleton';
import { PaperCard } from '../features/papers/PaperCard';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import { indexStatesById, useLibraryStates } from '../hooks/useLibraryState';
import { usePapers } from '../hooks/usePapers';
import {
  PAPER_SORT_LABELS,
  type PaperListQuery,
  type PaperSort,
  type ReadStatus,
} from '../types/api';

const PER_PAGE = 20;
const SEARCH_DEBOUNCE_MS = 350;

type LibraryFilter = 'all' | 'favorite' | ReadStatus;

const FILTER_OPTIONS: ReadonlyArray<{ value: LibraryFilter; label: string }> = [
  { value: 'all', label: 'Все статьи' },
  { value: 'favorite', label: 'Избранное' },
  { value: 'unread', label: 'Непрочитанные' },
  { value: 'in_progress', label: 'Читаю' },
  { value: 'read', label: 'Прочитанные' },
];

const SORT_OPTIONS = Object.entries(PAPER_SORT_LABELS) as Array<[PaperSort, string]>;

/** Research Library: the locally persisted paper collection. */
export function LibraryPage() {
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<LibraryFilter>('all');
  const [sort, setSort] = useState<PaperSort>('newest');
  const [searchInput, setSearchInput] = useState('');
  const search = useDebouncedValue(searchInput, SEARCH_DEBOUNCE_MS).trim();

  // Filters, search and sorting are server-side: every combination is one
  // request whose `total` already describes the filtered result set.
  const query: PaperListQuery = { page, per_page: PER_PAGE, sort };
  if (search !== '') {
    query.q = search;
  }
  if (filter === 'favorite') {
    query.is_favorite = true;
  } else if (filter !== 'all') {
    query.read_status = filter;
  }

  const papers = usePapers(query);
  const paperIds = papers.data?.items.map((paper) => paper.id) ?? [];
  const states = useLibraryStates(paperIds);
  const stateById = states.data ? indexStatesById(states.data) : {};
  // Cards stay `aria-busy` instead of showing fake statuses while loading.
  const statesPending = paperIds.length > 0 && states.isPending;

  const hasActiveFilters = filter !== 'all' || search !== '';

  function resetFilters() {
    setFilter('all');
    setSearchInput('');
    setPage(1);
  }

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

      <div className="library-toolbar">
        <input
          type="search"
          className="input library-toolbar__search"
          placeholder="Поиск по названию или DOI"
          value={searchInput}
          onChange={(event) => {
            setSearchInput(event.target.value);
            setPage(1);
          }}
          aria-label="Поиск в библиотеке"
        />
        <label className="library-toolbar__sort">
          <span className="library-toolbar__sort-label">Сортировка</span>
          <select
            className="input input--select"
            value={sort}
            onChange={(event) => {
              setSort(event.target.value as PaperSort);
              setPage(1);
            }}
          >
            {SORT_OPTIONS.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="library-filters" role="group" aria-label="Фильтр библиотеки">
        {FILTER_OPTIONS.map((option) => (
          <button
            key={option.value}
            type="button"
            className={`chip ${filter === option.value ? 'chip--active' : ''}`}
            aria-pressed={filter === option.value}
            onClick={() => {
              setFilter(option.value);
              setPage(1);
            }}
          >
            {option.label}
          </button>
        ))}
      </div>

      {papers.isPending ? (
        <div className="library-loading">
          <p className="page__note" role="status">
            Загрузка библиотеки…
          </p>
          <Skeleton variant="card" count={4} />
        </div>
      ) : null}
      {papers.isError ? (
        <ErrorMessage error={papers.error} onRetry={() => void papers.refetch()} />
      ) : null}
      {papers.data ? (
        papers.data.items.length === 0 ? (
          hasActiveFilters ? (
            <EmptyState
              title="Ничего не найдено"
              description="По текущему запросу и фильтрам статей нет. Измените запрос или сбросьте фильтры."
              action={
                <Button variant="primary" onClick={resetFilters}>
                  Сбросить фильтры и поиск
                </Button>
              }
            />
          ) : (
            <EmptyState
              title="Библиотека пуста"
              description="Найдите статьи через Paper Discovery — результаты поиска сохраняются автоматически."
              action={
                <Link to="/search" className="btn btn--primary">
                  Перейти к поиску
                </Link>
              }
            />
          )
        ) : (
          <>
            <p className="page__count">
              {hasActiveFilters
                ? `Показано ${papers.data.items.length} из ${papers.data.total}`
                : `Всего статей: ${papers.data.total}`}
            </p>
            {states.error ? (
              <ErrorMessage error={states.error} onRetry={() => void states.refetch()} />
            ) : null}
            <div className="paper-list">
              {papers.data.items.map((paper) => (
                <PaperCard
                  key={paper.id}
                  paper={paper}
                  libraryState={stateById[paper.id] ?? null}
                  statePending={statesPending}
                />
              ))}
            </div>
            {statesPending ? (
              <p className="page__note" role="status">
                Состояния библиотеки загружаются…
              </p>
            ) : null}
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
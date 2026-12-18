import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SearchPage } from './SearchPage';
import { mockFetchRoutes, mockJsonResponse, renderWithProviders } from '../test/testUtils';
import type {
  Paper,
  PaperLibraryState,
  PaperSearchRequest,
  PaperSearchResponse,
} from '../types/api';

function makePaper(id: number): Paper {
  return {
    id,
    source: 'openalex',
    external_id: `W${id}`,
    title: `Paper number ${id}`,
    doi: null,
    publication_year: 2023,
    publication_date: null,
    abstract: null,
    authors: [],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  };
}

function searchPage(items: Paper[], total = items.length): PaperSearchResponse {
  return { items, total, page: 1, per_page: 20 };
}

/** Echo the requested `paper_ids` back as default states (batch endpoint). */
function batchStatesResponse(input: string | URL | Request): Response {
  const url = new URL(String(input), 'http://test');
  const items: PaperLibraryState[] = url.searchParams
    .getAll('paper_ids')
    .map((id) => ({ paper_id: Number(id), is_favorite: false, read_status: 'unread' }));
  return mockJsonResponse(200, { items });
}

const batchRoute = { match: /library-states/, response: batchStatesResponse };

describe('SearchPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('sends the query to POST /papers/search and renders results', async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetchRoutes([
      {
        match: /^\/api\/v1\/papers\/search$/,
        response: mockJsonResponse(200, searchPage([makePaper(1), makePaper(2)], 2)),
      },
      batchRoute,
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<SearchPage />);

    await user.type(screen.getByRole('searchbox', { name: 'Поисковый запрос' }), 'neural networks');
    await user.click(screen.getByRole('button', { name: 'Найти' }));

    expect(await screen.findByText('Найдено: 2')).toBeInTheDocument();
    expect(screen.getByText('Paper number 1')).toBeInTheDocument();
    expect(screen.getByText('Paper number 2')).toBeInTheDocument();

    const calledBody = JSON.parse(fetchMock.mock.calls[0][1].body as string) as { query: string };
    expect(calledBody.query).toBe('neural networks');
  });

  it('confirms that the shown results were saved to the local library', async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        {
          match: /^\/api\/v1\/papers\/search$/,
          response: mockJsonResponse(200, searchPage([makePaper(1)], 1)),
        },
        batchRoute,
      ]),
    );
    renderWithProviders(<SearchPage />);

    await user.type(screen.getByRole('searchbox', { name: 'Поисковый запрос' }), 'quantum');
    await user.click(screen.getByRole('button', { name: 'Найти' }));

    expect(
      await screen.findByText('Показанные результаты сохранены в локальную библиотеку.'),
    ).toBeInTheDocument();
  });

  it('enables library controls once the batch states have loaded', async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetchRoutes([
      {
        match: /^\/api\/v1\/papers\/search$/,
        response: mockJsonResponse(200, searchPage([makePaper(1)], 1)),
      },
      batchRoute,
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<SearchPage />);

    await user.type(screen.getByRole('searchbox', { name: 'Поисковый запрос' }), 'quantum');
    await user.click(screen.getByRole('button', { name: 'Найти' }));

    const favorite = await screen.findByRole('button', {
      name: 'Добавить в избранное',
    });
    await waitFor(() => expect(favorite).toBeEnabled());
    expect(screen.getByRole('button', { name: /Статус чтения: Не прочитано/ })).toBeEnabled();
  });

  it('pages through results while keeping the current query', async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetchRoutes([
      {
        match: /^\/api\/v1\/papers\/search$/,
        response: (_input: string | URL | Request, init?: RequestInit) => {
          const body = JSON.parse(init?.body as string) as {
            query: string;
            page: number;
            per_page: number;
          };
          const count = body.page === 1 ? 20 : 5;
          const items = Array.from(
            { length: count },
            (_, index) => makePaper((body.page - 1) * 20 + index + 1),
          );
          return mockJsonResponse(200, { items, total: 25, page: body.page, per_page: 20 });
        },
      },
      batchRoute,
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<SearchPage />);

    await user.type(screen.getByRole('searchbox', { name: 'Поисковый запрос' }), 'neural networks');
    await user.click(screen.getByRole('button', { name: 'Найти' }));
    expect(await screen.findByText('Страница 1 из 2')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Вперёд →' }));

    await waitFor(() => {
      const searchCalls = fetchMock.mock.calls.filter(([input]) =>
        /^\/api\/v1\/papers\/search$/.test(String(input)),
      );
      expect(searchCalls).toHaveLength(2);
      const secondBody = JSON.parse(searchCalls[1][1]?.body as string) as PaperSearchRequest;
      expect(secondBody).toMatchObject({ query: 'neural networks', page: 2, per_page: 20 });
    });
    expect(await screen.findByText('Страница 2 из 2')).toBeInTheDocument();
  });

  it('shows an empty state when the provider returns no results', async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        { match: /^\/api\/v1\/papers\/search$/, response: mockJsonResponse(200, searchPage([])) },
      ]),
    );
    renderWithProviders(<SearchPage />);

    await user.type(screen.getByRole('searchbox', { name: 'Поисковый запрос' }), 'zzz nothing');
    await user.click(screen.getByRole('button', { name: 'Найти' }));

    expect(await screen.findByText('Ничего не найдено')).toBeInTheDocument();
  });

  it('shows an error panel on upstream provider failure (503)', async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        {
          match: /^\/api\/v1\/papers\/search$/,
          response: () =>
            mockJsonResponse(503, { detail: 'Upstream provider unavailable.' }),
        },
      ]),
    );
    renderWithProviders(<SearchPage />);

    await user.type(screen.getByRole('searchbox', { name: 'Поисковый запрос' }), 'quantum');
    await user.click(screen.getByRole('button', { name: 'Найти' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/недоступен/i);
    expect(alert).toHaveTextContent('Upstream provider unavailable.');
  });
});
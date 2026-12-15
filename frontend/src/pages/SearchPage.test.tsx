import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SearchPage } from './SearchPage';
import { mockFetchRoutes, mockJsonResponse, renderWithProviders } from '../test/testUtils';
import type { Paper, PaperSearchResponse } from '../types/api';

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
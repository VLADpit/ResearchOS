import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { LibraryPage } from './LibraryPage';
import { mockFetchRoutes, mockJsonResponse, renderWithProviders } from '../test/testUtils';
import type { Paper, PaperLibraryState, PaperSearchResponse } from '../types/api';

function makePaper(overrides: Partial<Paper> = {}): Paper {
  return {
    id: 1,
    source: 'openalex',
    external_id: 'W123',
    title: 'Quantum machine learning survey',
    doi: '10.1234/example',
    publication_year: 2024,
    publication_date: '2024-05-01',
    abstract: 'A survey of quantum machine learning methods.',
    authors: [{ name: 'Ada Lovelace', author_id: 'A1' }],
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

function paperPage(items: Paper[], total = items.length): PaperSearchResponse {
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

/**
 * Listing route that serves 25 papers over two pages and a smaller
 * filtered set (2 favorites), so pagination and filtered totals are real.
 */
function listingResponse(input: string | URL | Request): Response {
  const url = new URL(String(input), 'http://test');
  const page = Number(url.searchParams.get('page') ?? '1');
  const filtered = url.searchParams.has('is_favorite');
  const items = filtered
    ? [makePaper({ id: 1 }), makePaper({ id: 2, title: 'Second favorite' })]
    : Array.from({ length: 20 }, (_, index) =>
        makePaper({ id: (page - 1) * 20 + index + 1 }),
      );
  return mockJsonResponse(200, {
    items,
    total: filtered ? 2 : 25,
    page,
    per_page: 20,
  });
}

function fullLibraryRoutes() {
  return [
    { match: /^\/api\/v1\/papers\?/, response: listingResponse },
    { match: /library-states/, response: batchStatesResponse },
  ];
}

function fetchUrls(fetchMock: ReturnType<typeof mockFetchRoutes>): string[] {
  return fetchMock.mock.calls.map(([input]) => String(input));
}

describe('LibraryPage', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('shows a loading state while the library request is pending', () => {
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(new Promise(() => undefined)));
    renderWithProviders(<LibraryPage />);
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  it('renders saved papers with title, year and DOI link', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        {
          match: /^\/api\/v1\/papers\?/,
          response: mockJsonResponse(200, paperPage([makePaper()])),
        },
        { match: /library-states/, response: batchStatesResponse },
      ]),
    );
    renderWithProviders(<LibraryPage />);

    expect(await screen.findByText('Quantum machine learning survey')).toBeInTheDocument();
    expect(screen.getByText('Ada Lovelace')).toBeInTheDocument();
    expect(screen.getByText('2024')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '10.1234/example' })).toHaveAttribute(
      'href',
      'https://doi.org/10.1234/example',
    );
    expect(screen.getByRole('link', { name: /Quantum machine learning survey/ })).toHaveAttribute(
      'href',
      '/papers/1',
    );
  });

  it('shows an empty state when the library has no papers', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        { match: /^\/api\/v1\/papers\?/, response: mockJsonResponse(200, paperPage([])) },
      ]),
    );
    renderWithProviders(<LibraryPage />);

    expect(await screen.findByText('Библиотека пуста')).toBeInTheDocument();
  });

  it('shows an error panel when the backend is unreachable', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')));
    renderWithProviders(<LibraryPage />);

    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/сервер/i);
    expect(screen.getByRole('button', { name: 'Повторить' })).toBeInTheDocument();
  });

  it('shows the server total, not a client-side filtered count', async () => {
    vi.stubGlobal('fetch', mockFetchRoutes(fullLibraryRoutes()));
    renderWithProviders(<LibraryPage />);

    expect(await screen.findByText('Всего статей: 25')).toBeInTheDocument();
  });

  it('sends the favorite filter to the server and shows the filtered total', async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetchRoutes(fullLibraryRoutes());
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<LibraryPage />);
    await screen.findByText('Всего статей: 25');

    await user.click(screen.getByRole('button', { name: 'Избранное' }));

    await waitFor(() => {
      expect(fetchUrls(fetchMock).some((url) => url.includes('is_favorite=true'))).toBe(true);
    });
    expect(await screen.findByText('Показано 2 из 2')).toBeInTheDocument();
  });

  it('debounces the library search before hitting the server', async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetchRoutes(fullLibraryRoutes());
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<LibraryPage />);
    await screen.findByText('Всего статей: 25');

    await user.type(screen.getByRole('searchbox', { name: 'Поиск в библиотеке' }), 'quantum');

    // No request during the debounce window...
    expect(fetchUrls(fetchMock).filter((url) => url.includes('q='))).toHaveLength(0);
    // ...and exactly one request with the settled term afterwards.
    await waitFor(
      () => {
        expect(fetchUrls(fetchMock).some((url) => url.includes('q=quantum'))).toBe(true);
      },
      { timeout: 2000 },
    );
  });

  it('resets to the first page when the filter changes', async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetchRoutes(fullLibraryRoutes());
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<LibraryPage />);
    await screen.findByText('Всего статей: 25');

    await user.click(screen.getByRole('button', { name: 'Вперёд →' }));
    await waitFor(() => {
      expect(fetchUrls(fetchMock).some((url) => url.includes('page=2'))).toBe(true);
    });

    await user.click(screen.getByRole('button', { name: 'Избранное' }));
    await waitFor(() => {
      const listingUrls = fetchUrls(fetchMock).filter((url) =>
        url.startsWith('/api/v1/papers?'),
      );
      expect(listingUrls[listingUrls.length - 1]).toContain('page=1');
      expect(listingUrls[listingUrls.length - 1]).toContain('is_favorite=true');
    });
  });

  it('marks cards busy instead of showing fake statuses while states load', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((input: string | URL | Request) => {
        if (/library-states/.test(String(input))) {
          // Never resolves: states stay in flight for the whole test.
          return new Promise(() => undefined);
        }
        return Promise.resolve(
          mockJsonResponse(200, paperPage([makePaper()])),
        ) as Promise<Response>;
      }),
    );
    renderWithProviders(<LibraryPage />);

    const title = await screen.findByText('Quantum machine learning survey');
    const card = title.closest('article');
    expect(card).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByText('Состояния библиотеки загружаются…')).toBeInTheDocument();
  });
});
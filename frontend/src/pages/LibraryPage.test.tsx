import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { LibraryPage } from './LibraryPage';
import { mockFetchRoutes, mockJsonResponse, renderWithProviders } from '../test/testUtils';
import type { Paper, PaperSearchResponse } from '../types/api';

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
});
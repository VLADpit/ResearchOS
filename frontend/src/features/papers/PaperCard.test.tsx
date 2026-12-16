import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { PaperCard } from './PaperCard';
import { formatAuthors } from './paperFormat';
import { renderWithProviders } from '../../test/testUtils';
import type { Paper } from '../../types/api';

const basePaper: Paper = {
  id: 7,
  source: 'openalex',
  external_id: 'W777',
  title: 'Test paper',
  doi: null,
  publication_year: null,
  publication_date: null,
  abstract: null,
  authors: [],
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

describe('PaperCard', () => {
  it('links to the paper detail page and shows a DOI placeholder when absent', () => {
    renderWithProviders(<PaperCard paper={basePaper} libraryState={null} />, {
      route: '/papers/7',
    });

    const titleLink = screen.getByRole('link', { name: 'Test paper' });
    expect(titleLink).toHaveAttribute('href', '/papers/7');
    expect(screen.getByText('Авторы не указаны')).toBeInTheDocument();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
  });

  it('truncates long author lists', () => {
    const authors = Array.from({ length: 8 }, (_, index) => ({
      name: `Author ${index + 1}`,
      author_id: null,
    }));
    const line = formatAuthors([...authors]);
    expect(line).toContain('Author 6');
    expect(line).toContain('и др. (+2)');
    expect(line).not.toContain('Author 7');
  });
});
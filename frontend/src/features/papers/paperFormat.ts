import type { Author, Paper } from '../../types/api';

const MAX_DISPLAYED_AUTHORS = 6;

/** Render authors as a readable line, truncating long author lists. */
export function formatAuthors(authors: Author[]): string {
  if (authors.length === 0) {
    return 'Авторы не указаны';
  }
  const names = authors
    .slice(0, MAX_DISPLAYED_AUTHORS)
    .map((author) => author.name ?? author.author_id ?? 'Без имени')
    .filter((name) => name.length > 0);
  if (names.length === 0) {
    return 'Авторы не указаны';
  }
  const suffix =
    authors.length > MAX_DISPLAYED_AUTHORS ? ` и др. (+${authors.length - MAX_DISPLAYED_AUTHORS})` : '';
  return names.join(', ') + suffix;
}

/** Short human-readable label for a paper's provider identity. */
export function paperSourceLabel(paper: Paper): string {
  return `${paper.source}: ${paper.external_id}`;
}
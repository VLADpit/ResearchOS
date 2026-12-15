import { Link } from 'react-router-dom';
import type { Paper } from '../../types/api';
import { formatAuthors } from './paperFormat';

/** Compact research-library card linking to the paper detail page. */
export function PaperCard({ paper }: { paper: Paper }) {
  return (
    <article className="paper-card">
      <div className="paper-card__header">
        <h3 className="paper-card__title">
          <Link to={`/papers/${paper.id}`}>{paper.title}</Link>
        </h3>
        <span className="badge badge--neutral">{paper.source}</span>
      </div>
      <p className="paper-card__authors">{formatAuthors(paper.authors)}</p>
      <dl className="paper-card__meta">
        <div className="paper-card__meta-item">
          <dt>Год</dt>
          <dd>{paper.publication_year ?? '—'}</dd>
        </div>
        <div className="paper-card__meta-item">
          <dt>DOI</dt>
          <dd>
            {paper.doi ? (
              <a
                href={`https://doi.org/${paper.doi}`}
                target="_blank"
                rel="noreferrer"
              >
                {paper.doi}
              </a>
            ) : (
              '—'
            )}
          </dd>
        </div>
      </dl>
      {paper.abstract ? (
        <p className="paper-card__abstract">{paper.abstract}</p>
      ) : null}
    </article>
  );
}
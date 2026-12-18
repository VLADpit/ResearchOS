import { Link } from 'react-router-dom';
import type { Paper, PaperLibraryState } from '../../types/api';
import { formatAuthors } from './paperFormat';
import { LibraryStateControls } from './LibraryStateControls';

/** Compact research-library card linking to the paper detail page. */
export function PaperCard({
  paper,
  libraryState,
  statePending = false,
}: {
  paper: Paper;
  libraryState: PaperLibraryState | null;
  /**
   * True while the batch library-state request is in flight. The card is
   * marked `aria-busy` and never shows fake statuses before real ones arrive.
   */
  statePending?: boolean;
}) {
  return (
    <article className="paper-card" aria-busy={statePending || undefined}>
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
      <div className="paper-card__controls">
        <LibraryStateControls
          paperId={paper.id}
          state={libraryState}
          variant="compact"
        />
      </div>
    </article>
  );
}
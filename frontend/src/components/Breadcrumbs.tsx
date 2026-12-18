import { Link } from 'react-router-dom';

export interface BreadcrumbItem {
  label: string;
  /** Omit for the current (last) page: it renders as plain text. */
  to?: string;
}

interface BreadcrumbsProps {
  items: BreadcrumbItem[];
}

/**
 * Human-readable breadcrumbs (audit §2.3): real labels — e.g. the paper
 * title from the `usePaper` cache — instead of technical "#id" references.
 */
export function Breadcrumbs({ items }: BreadcrumbsProps) {
  return (
    <nav className="breadcrumb" aria-label="Навигация">
      <ol className="breadcrumb__list">
        {items.map((item, index) => {
          const isCurrent = index === items.length - 1 || item.to === undefined;
          return (
            <li key={`${index}-${item.label}`} className="breadcrumb__item">
              {isCurrent || !item.to ? (
                <span className="breadcrumb__current" aria-current="page">
                  {item.label}
                </span>
              ) : (
                <Link className="breadcrumb__link" to={item.to}>
                  {item.label}
                </Link>
              )}
              {index < items.length - 1 ? (
                <span className="breadcrumb__separator" aria-hidden="true">
                  /
                </span>
              ) : null}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
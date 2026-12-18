import type { ReactNode } from 'react';

interface CardProps {
  /** Optional heading rendered in the card header. */
  title?: string;
  /** `raised` for primary containers, `sunken` for inline sections. */
  variant?: 'raised' | 'sunken';
  actions?: ReactNode;
  children: ReactNode;
}

/**
 * Generic container: header (title + actions) over body (audit §5.1).
 * Hierarchy is built with borders and surfaces, not heavy shadows.
 */
export function Card({ title, variant = 'raised', actions, children }: CardProps) {
  return (
    <section className={`card card--${variant}`}>
      {title ? (
        <header className="card__header">
          <h2 className="card__title">{title}</h2>
          {actions ? <div className="card__actions">{actions}</div> : null}
        </header>
      ) : null}
      <div className="card__body">{children}</div>
    </section>
  );
}
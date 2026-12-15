import { Link } from 'react-router-dom';
import { EmptyState } from '../components/EmptyState';

/** Fallback route for unknown paths. */
export function NotFoundPage() {
  return (
    <div className="page">
      <EmptyState
        title="Страница не найдена"
        description="Проверьте адрес или вернитесь в библиотеку."
        action={
          <Link to="/" className="btn btn--primary">
            В библиотеку
          </Link>
        }
      />
    </div>
  );
}
import { ApiError } from '../api/client';

function messageFrom(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return 'Неизвестная ошибка.';
}

interface ErrorMessageProps {
  error: unknown;
  onRetry?: () => void;
}

/** Inline error panel with an optional retry action. */
export function ErrorMessage({ error, onRetry }: ErrorMessageProps) {
  return (
    <div className="error-panel" role="alert">
      <p className="error-panel__text">{messageFrom(error)}</p>
      {onRetry ? (
        <button type="button" className="btn btn--secondary" onClick={onRetry}>
          Повторить
        </button>
      ) : null}
    </div>
  );
}
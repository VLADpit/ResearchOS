import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Link } from 'react-router-dom';

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
}

/**
 * Route-level error boundary (audit §6.7): a render error inside the routed
 * page must not take down the whole Tauri window. Recovery options: reload
 * the app or go back to the library. The error itself is logged for
 * developers, never shown as a raw stack trace to the user.
 */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, errorInfo: ErrorInfo): void {
    console.error('ResearchOS render error:', error.message, errorInfo.componentStack);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="error-boundary" role="alert">
          <h1 className="page__title">Что-то пошло не так</h1>
          <p className="page__subtitle">
            Не удалось отобразить эту страницу. Попробуйте перезагрузить приложение или
            вернитесь в библиотеку.
          </p>
          <div className="error-boundary__actions">
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => window.location.reload()}
            >
              Перезагрузить
            </button>
            <Link to="/" className="btn btn--secondary">
              В библиотеку
            </Link>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
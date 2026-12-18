import { Outlet } from 'react-router-dom';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { Sidebar } from './Sidebar';

/**
 * Application shell (audit §2): persistent sidebar navigation plus the routed
 * working area. The footer was removed to reclaim vertical space in the
 * 1024x680 minimum window; render errors are caught by the boundary.
 */
export function AppLayout() {
  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        К содержимому
      </a>
      <Sidebar />
      <main id="main-content" className="app-main">
        <div className="app-main__inner">
          <ErrorBoundary>
            <Outlet />
          </ErrorBoundary>
        </div>
      </main>
    </div>
  );
}
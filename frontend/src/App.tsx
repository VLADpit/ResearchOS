import { Route, Routes } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { ToastProvider } from './components/Toast';
import { AppLayout } from './layouts/AppLayout';
import { LibraryPage } from './pages/LibraryPage';
import { NotFoundPage } from './pages/NotFoundPage';
import { PaperDetailPage } from './pages/PaperDetailPage';
import { ReaderPage } from './features/reader/ReaderPage';
import { SearchPage } from './pages/SearchPage';
import { SettingsPage } from './pages/SettingsPage';

/** Route table for the research workspace. */
export function App() {
  return (
    <ToastProvider>
      <ErrorBoundary>
        <Routes>
          <Route element={<AppLayout />}>
            <Route index element={<LibraryPage />} />
            <Route path="search" element={<SearchPage />} />
            <Route path="papers/:paperId" element={<PaperDetailPage />} />
            <Route
              path="papers/:paperId/documents/:documentId/reader"
              element={<ReaderPage />}
            />
            <Route path="settings" element={<SettingsPage />} />
            <Route path="*" element={<NotFoundPage />} />
          </Route>
        </Routes>
      </ErrorBoundary>
    </ToastProvider>
  );
}
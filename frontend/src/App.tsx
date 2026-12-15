import { Route, Routes } from 'react-router-dom';
import { AppLayout } from './layouts/AppLayout';
import { LibraryPage } from './pages/LibraryPage';
import { NotFoundPage } from './pages/NotFoundPage';
import { PaperDetailPage } from './pages/PaperDetailPage';
import { ReaderPage } from './features/reader/ReaderPage';
import { SearchPage } from './pages/SearchPage';

/** Route table for the research workspace. */
export function App() {
  return (
    <Routes>
      <Route element={<AppLayout />}>
        <Route index element={<LibraryPage />} />
        <Route path="search" element={<SearchPage />} />
        <Route path="papers/:paperId" element={<PaperDetailPage />} />
        <Route
          path="papers/:paperId/documents/:documentId/reader"
          element={<ReaderPage />}
        />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
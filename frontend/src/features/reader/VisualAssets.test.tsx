import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { ReaderPage } from './ReaderPage';
import { renderWithProviders, mockFetchRoutes } from '../../test/testUtils';
import type {
  DocumentRecord,
  LatestStructuredExtractionResponse,
  VisualAsset,
  VisualAssetListResponse,
  VisualRun,
  VisualRunListResponse,
} from '../../types/api';

const COMPLETED_DOCUMENT: DocumentRecord = {
  id: 11,
  paper_id: 7,
  original_filename: 'paper.pdf',
  mime_type: 'application/pdf',
  file_size_bytes: 1024,
  sha256_checksum: 'ab'.repeat(32),
  status: 'completed',
  processing_stage: 'completed',
  stage_started_at: '2026-01-01T00:00:00Z',
  origin: 'manual_upload',
  source_url: null,
  attempts: 1,
  error_code: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-02T00:00:00Z',
};

const STRUCTURED: LatestStructuredExtractionResponse = {
  available: true,
  extraction: {
    id: 21,
    source_extraction_id: 31,
    structurer_name: 'heuristic-segmenter',
    structurer_version: '0.1.0',
    input_sha256: 'cd'.repeat(32),
    created_at: '2026-01-02T00:00:00Z',
    structured_data: {
      schema_version: 1,
      structurer_name: 'heuristic-segmenter',
      structurer_version: '0.1.0',
      page_count: 2,
      sections: [
        {
          section_id: 'sec-intro',
          heading: '1 Introduction',
          heading_level: 1,
          heading_span: null,
          classification: { label: 'introduction', method: 'alias-map-1', evidence: 'alias_match' },
          paragraphs: [
            {
              index: 0,
              text: 'We study things.',
              spans: [{ page_number: 1, start_offset: 0, end_offset: 16, raw_text: 'x' }],
            },
          ],
        },
      ],
    },
    warnings: [],
  },
};

function visualRun(overrides: Partial<VisualRun> = {}): VisualRun {
  return {
    id: 5,
    document_id: 11,
    source_extraction_id: 31,
    extractor_name: 'pypdf-embedded',
    extractor_version: '0.2.0',
    status: 'completed',
    attempts: 1,
    page_count: 2,
    asset_count: 2,
    error_code: null,
    warnings: [],
    completed_at: '2026-01-05T00:00:00Z',
    created_at: '2026-01-05T00:00:00Z',
    updated_at: '2026-01-05T00:01:00Z',
    ...overrides,
  };
}

function visualAsset(overrides: Partial<VisualAsset> = {}): VisualAsset {
  return {
    id: 101,
    run_id: 5,
    page_number: 1,
    ordinal: 0,
    method: 'embedded_raster',
    asset_type: 'unknown',
    type_source: 'default',
    type_confidence: null,
    bbox: null,
    page_rotation: 0,
    pixel_width: 300,
    pixel_height: 200,
    mime_type: 'image/png',
    file_size_bytes: 2048,
    content_sha256: 'ef'.repeat(32),
    source_xref: 42,
    caption_text: null,
    caption_number: null,
    caption_kind: null,
    caption_confidence: null,
    caption_position: null,
    caption_provenance: null,
    group_key: null,
    ambiguity_flags: [],
    warnings: [],
    created_at: '2026-01-05T00:01:00Z',
    ...overrides,
  };
}

function assetPage(items: VisualAsset[], total: number, page = 1): VisualAssetListResponse {
  return { items, total, page, per_page: 20 };
}

const READER_ROUTE = '/papers/7/documents/11/reader';

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function baseRoutes(
  overrides: Array<{
    match: RegExp;
    response: Response | ((input: string | URL | Request, init?: RequestInit) => Response);
  }> = [],
) {
  // Overrides are searched first: mockFetchRoutes returns the first match.
  return mockFetchRoutes([
    ...overrides,
    { match: /\/documents\/11$/, response: jsonResponse(200, COMPLETED_DOCUMENT) },
    { match: /structured-extractions\/latest/, response: jsonResponse(200, STRUCTURED) },
    { match: /translations$/, response: jsonResponse(200, { items: [], total: 0 }) },
    { match: /reading-position$/, response: jsonResponse(200, null) },
    { match: /\/visual-runs$/, response: jsonResponse(200, { items: [], total: 0 }) },
    {
      match: /\/visual-assets\/\d+\/content/,
      response: () =>
        new Response('png-bytes', { status: 200, headers: { 'Content-Type': 'image/png' } }),
    },
  ]);
}

function renderReader() {
  return renderWithProviders(
    <Routes>
      <Route path="papers/:paperId/documents/:documentId/reader" element={<ReaderPage />} />
    </Routes>,
    { route: READER_ROUTE },
  );
}

let createObjectURL: typeof URL.createObjectURL;
let revokeObjectURL: typeof URL.revokeObjectURL;

beforeAll(() => {
  // jsdom lacks blob URL support: stub the lifecycle the hook relies on.
  createObjectURL = URL.createObjectURL;
  revokeObjectURL = URL.revokeObjectURL;
  URL.createObjectURL = vi.fn(() => 'blob:mock-asset');
  URL.revokeObjectURL = vi.fn();
});

afterAll(() => {
  URL.createObjectURL = createObjectURL;
  URL.revokeObjectURL = revokeObjectURL;
});

beforeEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
});
describe('ReaderPage — visual extraction launch', () => {
  it('offers separate V2 and V3 extraction actions that never fire automatically', async () => {
    const fetchMock = baseRoutes();
    vi.stubGlobal('fetch', fetchMock);
    renderReader();

    // Both launch buttons are visible before any click, and no POST happened.
    await screen.findByRole('button', { name: 'Извлечь встроенные изображения' });
    expect(screen.getByRole('button', { name: 'Извлечь области PDF' })).toBeInTheDocument();
    const postsBefore = fetchMock.mock.calls.filter(
      ([, init]) => (init as { method?: string } | undefined)?.method === 'POST',
    );
    expect(postsBefore).toHaveLength(0);

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Извлечь встроенные изображения' }));
    await waitFor(() => {
      const called = fetchMock.mock.calls.some(
        ([input]) => String(input).includes('/visual-runs/embedded-raster'),
      );
      expect(called).toBe(true);
    });

    await user.click(screen.getByRole('button', { name: 'Извлечь области PDF' }));
    await waitFor(() => {
      const called = fetchMock.mock.calls.some(
        ([input]) => String(input).includes('/visual-runs/rendered-region'),
      );
      expect(called).toBe(true);
    });
  });

  it('shows the active-run status while a V2 extraction is processing', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /\/visual-runs$/,
          response: jsonResponse(200, {
            items: [
              visualRun({
                status: 'processing',
                attempts: 2,
                completed_at: null,
                asset_count: 0,
              }),
            ],
            total: 1,
          } satisfies VisualRunListResponse),
        },
      ]),
    );
    renderReader();

    expect(await screen.findByText(/Извлечение выполняется/)).toBeInTheDocument();
    expect(screen.getByText(/попытка 2/)).toBeInTheDocument();
  });

  it('offers a manual retry after a failed run and never auto-retries', async () => {
    const fetchMock = baseRoutes([
      {
        match: /\/visual-runs$/,
        response: jsonResponse(
          200,
          {
            items: [
              visualRun({
                status: 'failed',
                error_code: 'pdf_read_failed',
                completed_at: null,
                asset_count: 0,
              }),
            ],
            total: 1,
          } satisfies VisualRunListResponse,
        ),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderReader();

    expect(await screen.findByText(/завершился с ошибкой/)).toBeInTheDocument();
    expect(screen.getByText(/pdf_read_failed/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Повторить' })).toBeInTheDocument();
    const posts = fetchMock.mock.calls.filter(
      ([, init]) => (init as { method?: string } | undefined)?.method === 'POST',
    );
    expect(posts).toHaveLength(0);
  });
});

describe('ReaderPage — visual gallery', () => {
  it('renders thumbnails with page, type and warnings from a completed run', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /\/visual-runs$/,
          response: jsonResponse(200, { items: [visualRun()], total: 1 } satisfies VisualRunListResponse),
        },
        {
          match: /\/visual-runs\/5\/assets\?page=1/,
          response: jsonResponse(
            200,
            assetPage(
              [
                visualAsset(),
                visualAsset({ id: 102, ordinal: 1, page_number: 2, warnings: [{ code: 'sparse_region', page_number: 2, count: 1 }] }),
              ],
              2,
            ),
          ),
        },
      ]),
    );
    renderReader();

    expect(await screen.findByText(/Последний запуск завершено: материалов 2/)).toBeInTheDocument();
    // Thumbnails carry honest provenance: page + type; one asset has a warning.
    const thumbs = await screen.findAllByRole('button', { name: /Увеличить:/ });
    expect(thumbs).toHaveLength(2);
    expect(screen.getAllByText('с. 1 · Тип не определён').length).toBeGreaterThan(0);
    expect(screen.getByText('⚠ 1')).toBeInTheDocument();
    // The image bytes were fetched through the content endpoint as a blob URL.
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled());
  });

  it('pages through the asset gallery with the shared pagination controls', async () => {
    // Pagination only appears when the run has more assets than one page (20).
    const pageOne = Array.from({ length: 20 }, (_, index) =>
      visualAsset({ id: 200 + index, ordinal: index }),
    );
    const pageTwo = [visualAsset({ id: 220, ordinal: 20, page_number: 2 })];
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /\/visual-runs$/,
          response: jsonResponse(
            200,
            { items: [visualRun({ asset_count: 21 })], total: 1 } satisfies VisualRunListResponse),
        },
        {
          match: /\/visual-runs\/5\/assets\?page=1/,
          response: jsonResponse(200, assetPage(pageOne, 21)),
        },
        {
          match: /\/visual-runs\/5\/assets\?page=2/,
          response: jsonResponse(200, assetPage(pageTwo, 21, 2)),
        },
      ]),
    );
    renderReader();

    const user = userEvent.setup();
    await screen.findAllByRole('button', { name: /Увеличить:/ });
    await user.click(screen.getByRole('button', { name: /Вперёд/ }));
    expect(await screen.findByRole('button', { name: /Увеличить: с\. 2/ })).toBeInTheDocument();
    expect(screen.getByText('Страница 2 из 2')).toBeInTheDocument();
  });

  it('shows an honest empty state for a completed run without assets', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /\/visual-runs$/,
          response: jsonResponse(
            200,
            { items: [visualRun({ asset_count: 0 })], total: 1 } satisfies VisualRunListResponse),
        },
        {
          match: /\/visual-runs\/5\/assets\?page=1/,
          response: jsonResponse(200, assetPage([], 0)),
        },
      ]),
    );
    renderReader();

    expect(
      await screen.findByText(/визуальных материалов не найдено/),
    ).toBeInTheDocument();
  });
});

describe('ReaderPage — visual error states', () => {
  it('surfaces a run-history failure with a retry action', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        { match: /\/visual-runs$/, response: jsonResponse(503, { detail: 'Сервис недоступен.' }) },
      ]),
    );
    renderReader();

    expect(await screen.findByText(/Сервис временно недоступен/)).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Повторить' }).length).toBeGreaterThan(0);
  });

  it('surfaces a gallery asset listing failure inside the kind section', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /\/visual-runs$/,
          response: jsonResponse(200, { items: [visualRun()], total: 1 } satisfies VisualRunListResponse),
        },
        {
          match: /\/visual-runs\/5\/assets\?page=1/,
          response: jsonResponse(500, { detail: 'Internal error.' }),
        },
      ]),
    );
    renderReader();

    expect(await screen.findByText(/Ошибка запроса \(HTTP 500\)/)).toBeInTheDocument();
  });
});

describe('ReaderPage — visual zoom view', () => {
  it('opens a zoom modal with provenance details and closes on Escape', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /\/visual-runs$/,
          response: jsonResponse(200, { items: [visualRun()], total: 1 } satisfies VisualRunListResponse),
        },
        {
          match: /\/visual-runs\/5\/assets\?page=1/,
          response: jsonResponse(
            200,
            assetPage([visualAsset({ bbox: null, source_xref: 42 })], 1),
          ),
        },
      ]),
    );
    renderReader();

    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: /Увеличить: с\. 1/ }));

    const dialog = await screen.findByRole('dialog', { name: 'Просмотр изображения' });
    expect(dialog).toBeInTheDocument();
    // Provenance shown without invented precision: null bbox stays honest.
    expect(screen.getByText('не определены (метод не хранит размещение)')).toBeInTheDocument();
    expect(screen.getByText(/PDF xref 42/)).toBeInTheDocument();

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Просмотр изображения' })).not.toBeInTheDocument(),
    );
  });
});
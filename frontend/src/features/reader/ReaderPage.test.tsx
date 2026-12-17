import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Route, Routes } from 'react-router-dom';
import { ReaderPage } from './ReaderPage';
import { renderWithProviders, mockFetchRoutes } from '../../test/testUtils';
import type {
  DocumentRecord,
  LatestStructuredExtractionResponse,
  TranslatedSegment,
  TranslatedSegmentListResponse,
  TranslationRun,
  TranslationRunListResponse,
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
          classification: {
            label: 'introduction',
            method: 'alias-map-1',
            evidence: 'alias_match',
          },
          paragraphs: [
            {
              index: 0,
              text: 'We study things.',
              spans: [
                { page_number: 1, start_offset: 0, end_offset: 16, raw_text: 'We study things.' },
              ],
            },
          ],
        },
        {
          section_id: 'sec-methods',
          heading: '2 Methods',
          heading_level: 1,
          heading_span: null,
          classification: { label: 'methods', method: 'alias-map-1', evidence: 'alias_match' },
          paragraphs: [
            {
              index: 0,
              text: 'We measure things.',
              spans: [
                { page_number: 2, start_offset: 0, end_offset: 18, raw_text: 'We measure things.' },
              ],
            },
          ],
        },
      ],
    },
    warnings: [],
  },
};

const NO_TRANSLATION_RUNS: TranslationRunListResponse = { items: [], total: 0 };

function completedRun(): TranslationRun {
  return {
    id: 41,
    source_extraction_id: 21,
    provider_name: 'openai-compatible',
    provider_version: '1.0.0',
    model_name: 'test-model',
    source_language: 'en',
    target_language: 'ru',
    status: 'completed',
    attempts: 1,
    segment_count: 1,
    translated_count: 1,
    error_code: null,
    created_at: '2026-01-03T00:00:00Z',
    updated_at: '2026-01-03T01:00:00Z',
  };
}

function segmentPage(): TranslatedSegmentListResponse {
  const segment: TranslatedSegment = {
    id: 51,
    paragraph_id: 'ef'.repeat(32),
    section_position: 0,
    paragraph_index: 0,
    kind: 'paragraph',
    section_id: 'sec-intro',
    source_text: 'We study things.',
    source_spans: [],
    translated_text: 'Мы изучаем вещи.',
    preservation_flags: {
      numbers_preserved: true,
      citations_preserved: true,
      formulas_preserved: true,
      unicode_preserved: true,
    },
    warnings: [],
    created_at: '2026-01-03T01:00:00Z',
  };
  return { items: [segment], total: 1, page: 1, per_page: 100 };
}

const READER_ROUTE = '/papers/7/documents/11/reader';

/** Count fetch calls that used a specific HTTP method. */
function countMethod(
  fetchMock: ReturnType<typeof mockFetchRoutes>,
  method: string,
): number {
  return fetchMock.mock.calls.filter(
    ([, init]) => (init as { method?: string } | undefined)?.method === method,
  ).length;
}

/** Render the reader under a matching route so useParams resolves. */
function renderReader() {
  return renderWithProviders(
    <Routes>
      <Route path="papers/:paperId/documents/:documentId/reader" element={<ReaderPage />} />
    </Routes>,
    { route: READER_ROUTE },
  );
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
    {
      match: /\/documents\/11$/,
      response: new Response(JSON.stringify(COMPLETED_DOCUMENT), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    },
    {
      match: /structured-extractions\/latest/,
      response: new Response(JSON.stringify(STRUCTURED), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    },
    {
      match: /translations$/,
      response: new Response(JSON.stringify(NO_TRANSLATION_RUNS), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    },
    {
      // Visual run history is fetched on every Reader open (Task 07.4-V7).
      match: /\/visual-runs$/,
      response: new Response(JSON.stringify({ items: [], total: 0 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    },
    {
      // No saved reading position by default (Task 07.3-T2).
      match: /reading-position$/,
      response: new Response(JSON.stringify(null), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    },
  ]);
}

describe('ReaderPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  it('renders the structured text, table of contents and provenance', async () => {
    vi.stubGlobal('fetch', baseRoutes());
    renderReader();

    // The heading appears twice: in the table of contents and in the body.
    expect(await screen.findAllByText('1 Introduction')).toHaveLength(2);
    expect(screen.getByText('We study things.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '2 Methods' })).toBeInTheDocument();
    // Provenance from the first span page.
    expect(screen.getByText('с. 1')).toBeInTheDocument();
    // Translation is not available yet: the explicit action is offered.
    expect(screen.getByRole('button', { name: 'Перевести' })).toBeInTheDocument();
  });

  it('shows translated text and parallel mode when a completed run exists', async () => {
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /translations$/,
          response: new Response(
            JSON.stringify({ items: [completedRun()], total: 1 } satisfies TranslationRunListResponse),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        },
        {
          match: /segments\?page=1/,
          response: new Response(JSON.stringify(segmentPage()), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        },
      ]),
    );
    renderReader();

    // Translation renders only in non-original modes; switch to parallel EN/RU.
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Параллельно' }));
    expect(screen.getByText('We study things.')).toBeInTheDocument();
    expect(screen.getByText('Мы изучаем вещи.')).toBeInTheDocument();
  });

  it('pages through all translated segments (pagination)', async () => {
    const firstPage: TranslatedSegmentListResponse = { ...segmentPage(), total: 2 };
    const secondPage: TranslatedSegmentListResponse = {
      ...segmentPage(),
      items: [
        {
          ...segmentPage().items[0],
          id: 52,
          section_id: 'sec-methods',
          section_position: 1,
          translated_text: 'Методы переведены.',
        },
      ],
      total: 2,
      page: 2,
    };
    vi.stubGlobal(
      'fetch',
      baseRoutes([
        {
          match: /translations$/,
          response: new Response(
            JSON.stringify({ items: [completedRun()], total: 1 } satisfies TranslationRunListResponse),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        },
        {
          match: /segments\?page=1/,
          response: () =>
            new Response(JSON.stringify(firstPage), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
        },
        {
          match: /segments\?page=2/,
          response: () =>
            new Response(JSON.stringify(secondPage), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }),
        },
      ]),
    );
    renderReader();

    // Segments render in translation modes; switch to the translation view.
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Перевод' }));
    expect(await screen.findByText('Мы изучаем вещи.')).toBeInTheDocument();
    expect(await screen.findByText('Методы переведены.')).toBeInTheDocument();
  });
});
describe('ReaderPage — translation actions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  it('enqueues a translation only on the explicit action', async () => {
    const fetchMock = baseRoutes([
      {
        match: /translate$/,
        response: new Response(JSON.stringify({ run: completedRun(), created: true }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderReader();

    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Перевести' }));
    await waitFor(() => {
      const called = fetchMock.mock.calls.some(([input]) => String(input).includes('/translate'));
      expect(called).toBe(true);
    });
  });

  it('never auto-retries a terminal failed run but offers a manual retry', async () => {
    const failedRun: TranslationRun = {
      ...completedRun(),
      id: 42,
      status: 'failed',
      error_code: 'provider_error',
    };
    const fetchMock = baseRoutes([
      {
        match: /translations$/,
        response: new Response(
          JSON.stringify({ items: [failedRun], total: 1 } satisfies TranslationRunListResponse),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderReader();

    expect(await screen.findByText(/завершился с ошибкой/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Повторить перевод' })).toBeInTheDocument();
    // No automatic re-enqueue happened.
    const translateCalls = fetchMock.mock.calls.filter(([input]) =>
      String(input).includes('/translate'),
    );
    expect(translateCalls).toHaveLength(0);
  });

  it('shows the processing-in-progress state without structured text', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([
        {
          match: /\/documents\/11$/,
          response: new Response(
            JSON.stringify({
              ...COMPLETED_DOCUMENT,
              status: 'processing',
              processing_stage: 'extracting',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          ),
        },
        {
          match: /structured-extractions\/latest/,
          response: new Response(JSON.stringify({ available: false, extraction: null }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        },
      ]),
    );
    renderReader();

    expect(await screen.findByText('Обработка ещё не завершена')).toBeInTheDocument();
  });

  it('saves the reading position to the backend after the debounce window', async () => {
    const fetchMock = baseRoutes([
      {
        match: /reading-position$/,
        response: (_input, init) =>
          init?.method === 'PUT'
            ? new Response(
                JSON.stringify({
                  paper_id: 7,
                  document_id: 11,
                  structured_extraction_id: 21,
                  section_id: 'sec-methods',
                  paragraph_index: 0,
                  updated_at: '2026-01-04T00:00:00Z',
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } },
              )
            : // GET: nothing saved yet, so the reader starts from the top.
              new Response(JSON.stringify(null), {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
              }),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderReader();
    await screen.findByText('We study things.');

    const scrollRegion = screen.getByRole('region', { name: 'Текст статьи' });
    scrollRegion.scrollTop = 120;
    scrollRegion.dispatchEvent(new Event('scroll'));

    // Nothing is sent before the debounce window elapses...
    expect(countMethod(fetchMock, 'PUT')).toBe(0);

    // ...and exactly one PUT follows, confirming with the backend response.
    await waitFor(() => expect(countMethod(fetchMock, 'PUT')).toBe(1), { timeout: 3000 });
    expect(await screen.findByText('Позиция сохранена')).toBeInTheDocument();
  });

  it('does not re-send the position while it has not changed', async () => {
    const fetchMock = baseRoutes();
    vi.stubGlobal('fetch', fetchMock);
    const { unmount } = renderReader();
    await screen.findByText('We study things.');

    const scrollRegion = screen.getByRole('region', { name: 'Текст статьи' });
    scrollRegion.scrollTop = 120;
    scrollRegion.dispatchEvent(new Event('scroll'));
    scrollRegion.dispatchEvent(new Event('scroll'));
    scrollRegion.dispatchEvent(new Event('scroll'));

    await waitFor(() => expect(countMethod(fetchMock, 'PUT')).toBeLessThanOrEqual(1), {
      timeout: 3000,
    });
    unmount();
  });

  it('shows a safe notice for a stale saved position and does not overwrite it', async () => {
    const fetchMock = baseRoutes([
      {
        match: /reading-position$/,
        response: new Response(
          JSON.stringify({
            paper_id: 7,
            document_id: 11,
            // Pinned to an older structuring artifact: stale by contract.
            structured_extraction_id: 20,
            section_id: 'sec-intro',
            paragraph_index: 0,
            updated_at: '2026-01-04T00:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderReader();
    await screen.findByText('We study things.');

    expect(
      await screen.findByText(/Сохранённое место больше недоступно/),
    ).toBeInTheDocument();
    // The stale position is never automatically overwritten.
    expect(countMethod(fetchMock, 'PUT')).toBe(0);
  });

  it('restores a valid saved position without a notice or a redundant save', async () => {
    const fetchMock = baseRoutes([
      {
        match: /reading-position$/,
        response: new Response(
          JSON.stringify({
            paper_id: 7,
            document_id: 11,
            structured_extraction_id: 21,
            section_id: 'sec-intro',
            paragraph_index: 0,
            updated_at: '2026-01-04T00:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    const { unmount } = renderReader();
    await screen.findByText('We study things.');
    // Let the debounce/restore window fully elapse.
    await new Promise((resolve) => setTimeout(resolve, 1200));

    expect(screen.queryByText(/Сохранённое место больше недоступно/)).not.toBeInTheDocument();
    expect(countMethod(fetchMock, 'PUT')).toBe(0);
    unmount();
  });

  it('surfaces a save failure without resetting the local reading position', async () => {
    const fetchMock = baseRoutes([
      {
        match: /reading-position$/,
        response: (_input, init) =>
          init?.method === 'PUT'
            ? new Response(JSON.stringify({ detail: 'Сервис временно недоступен.' }), {
                status: 503,
                headers: { 'Content-Type': 'application/json' },
              })
            : new Response(JSON.stringify(null), {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
              }),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderReader();
    await screen.findByText('We study things.');

    const scrollRegion = screen.getByRole('region', { name: 'Текст статьи' });
    scrollRegion.scrollTop = 120;
    scrollRegion.dispatchEvent(new Event('scroll'));

    expect(await screen.findByText(/Не удалось сохранить позицию/)).toBeInTheDocument();
    // The local scroll position survives the failed save.
    expect(scrollRegion.scrollTop).toBe(120);
  });
});
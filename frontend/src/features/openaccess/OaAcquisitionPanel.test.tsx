import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { OaAcquisitionPanel } from './OaAcquisitionPanel';
import { renderWithProviders, mockFetchRoutes } from '../../test/testUtils';
import type { OADiscoveryResponse } from '../../types/api';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const AVAILABLE: OADiscoveryResponse = {
  available: true,
  candidates: [
    {
      url: 'https://oa.example.org/best.pdf',
      source_type: 'best_oa_location',
      landing_page_url: 'https://oa.example.org/',
      is_oa: true,
    },
    {
      url: 'https://arxiv.org/pdf/1234.pdf',
      source_type: 'location',
      landing_page_url: null,
      is_oa: true,
    },
  ],
  closed_only: false,
  reason: null,
};

const CLOSED_ONLY: OADiscoveryResponse = {
  available: false,
  candidates: [],
  closed_only: true,
  reason: 'locations_without_pdf',
};

describe('OaAcquisitionPanel', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('does not query until the explicit action is clicked', async () => {
    const fetchMock = mockFetchRoutes([
      { match: /open-access$/, response: () => json(AVAILABLE) },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<OaAcquisitionPanel paperId={7} hasDocuments={false} />);

    expect(screen.getByRole('button', { name: /Найти доступный PDF/ })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('lists discovered candidates and downloads on demand', async () => {
    const fetchMock = mockFetchRoutes([
      { match: /\/open-access$/, response: () => json(AVAILABLE) },
      {
        match: /documents\/open-access$/,
        response: () =>
          json(
            {
              id: 3,
              paper_id: 7,
              original_filename: 'best.pdf',
              mime_type: 'application/pdf',
              file_size_bytes: 100,
              sha256_checksum: 'ab'.repeat(32),
              status: 'pending',
              processing_stage: 'queued',
              stage_started_at: null,
              origin: 'open_access',
              source_url: 'https://oa.example.org/best.pdf',
              attempts: 0,
              error_code: null,
              created_at: '2026-01-01T00:00:00Z',
              updated_at: '2026-01-01T00:00:00Z',
            },
            201,
          ),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<OaAcquisitionPanel paperId={7} hasDocuments={false} />);

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Найти доступный PDF/ }));
    expect(await screen.findByText('https://oa.example.org/best.pdf')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Скачать' })).toHaveLength(2);

    await user.click(screen.getAllByRole('button', { name: 'Скачать' })[0]);
    await waitFor(() => {
      expect(screen.getByRole('status', { name: '' }) || screen.getByText(/поставлен в очередь/)).toBeInTheDocument();
    });
    const downloaded = fetchMock.mock.calls.some(([input]) =>
      String(input).includes('/documents/open-access'),
    );
    expect(downloaded).toBe(true);
  });

  it('warns when only closed links are published', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([{ match: /open-access$/, response: () => json(CLOSED_ONLY) }]),
    );
    renderWithProviders(<OaAcquisitionPanel paperId={7} hasDocuments={true} />);

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Найти доступный PDF/ }));
    expect(await screen.findByText(/доступна только по закрытым ссылкам/)).toBeInTheDocument();
  });

  it('shows the API error with a retry affordance', async () => {
    vi.stubGlobal(
      'fetch',
      mockFetchRoutes([{ match: /open-access$/, response: () => json({ detail: 'nope' }, 503) }]),
    );
    renderWithProviders(<OaAcquisitionPanel paperId={7} hasDocuments={false} />);

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /Найти доступный PDF/ }));
    expect(await screen.findByRole('button', { name: /Повторить/i })).toBeInTheDocument();
  });
});
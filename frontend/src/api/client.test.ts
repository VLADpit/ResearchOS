import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiRequest } from './client';

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('apiRequest', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it('returns parsed JSON for a successful GET', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse(200, { items: [], total: 0, page: 1, per_page: 20 }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const result = await apiRequest<{ items: unknown[] }>('/papers?page=1&per_page=20');

    expect(result.items).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const calledUrl = fetchMock.mock.calls[0][0] as string;
    expect(calledUrl).toMatch(/^\/api\/v1\/papers\?page=1&per_page=20$/);
  });

  it('serializes JSON request bodies with the JSON content type', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true }));
    vi.stubGlobal('fetch', fetchMock);

    await apiRequest<{ ok: boolean }>('/papers/search', {
      method: 'POST',
      json: { query: 'quantum', page: 1, per_page: 20 },
    });

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(init.method).toBe('POST');
    expect(init.body).toBe(JSON.stringify({ query: 'quantum', page: 1, per_page: 20 }));
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json');
  });

  it('maps HTTP 404 to a user-safe ApiError with the backend detail', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(async () => jsonResponse(404, { detail: 'Paper not found.' })),
    );

    const error = await apiRequest('/papers/999').catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(404);
    expect((error as ApiError).message).toContain('Paper not found.');
    expect((error as ApiError).message).toContain('не найден');
  });

  it.each([409, 413, 415, 422, 502, 503])('maps HTTP %i to a stable message', async (status) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status })));

    const error = await apiRequest('/anything').catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(status);
    expect((error as ApiError).message).not.toMatch(/HTTP \d+/);
  });

  it('handles non-JSON error responses without crashing', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('Internal Server Error', { status: 500 })),
    );

    const error = await apiRequest('/papers').catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(500);
  });

  it('converts network failures into a network-level ApiError', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockRejectedValue(new TypeError('Failed to fetch')),
    );

    const error = await apiRequest('/papers').catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBeNull();
    expect((error as ApiError).message).toMatch(/сервер/i);
  });

  it('rethrows abort errors unchanged', async () => {
    const abortError = new DOMException('Aborted', 'AbortError');
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(abortError));

    await expect(apiRequest('/papers')).rejects.toBe(abortError);
  });

  it('fails explicitly instead of using a hardcoded origin in packaged builds without runtime config', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse(200, { ok: true }));
    vi.stubGlobal('fetch', fetchMock);
    // Packaged builds run with DEV=false and must never fall back to a
    // hardcoded origin: the supervisor runtime config is the only allowed
    // source of the backend origin (it mirrors the CSP `connect-src` list).
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {};
    try {
      // Fresh module: the runtime-config cache is module state. The freshly
      // imported ApiError class is a distinct identity, so assert against it.
      vi.resetModules();
      const { apiRequest: freshApiRequest, ApiError: FreshApiError } = await import('./client');
      const error = await freshApiRequest('/papers').catch((reason: unknown) => reason);
      expect(error).toBeInstanceOf(FreshApiError);
      expect((error as ApiError).status).toBeNull();
      expect((error as ApiError).message).toMatch(/Backend не готов/);
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });

  it('routes API calls through the same-origin path inside Tauri dev mode', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse(200, { ok: true }));
    vi.stubGlobal('fetch', fetchMock);
    // `tauri dev` loads the window from the Vite dev server, so the Tauri
    // runtime must keep using the same-origin /api path and let the Vite
    // dev proxy forward requests to the backend.
    vi.stubEnv('DEV', true);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {};
    try {
      await apiRequest('/papers');
      const calledUrl = fetchMock.mock.calls[0][0] as string;
      expect(calledUrl).toMatch(/^\/api\/v1\/papers$/);
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });

  it('uses the supervisor runtime origin and token in packaged builds', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse(200, { ok: true }));
    vi.stubGlobal('fetch', fetchMock);
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {
      invoke: vi.fn(
        async () => ({ baseUrl: 'http://127.0.0.1:8765', token: 'test-run-token' }),
      ),
    };
    try {
      await apiRequest('/papers');
      const [calledUrl, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(calledUrl).toMatch(/^http:\/\/127\.0\.0\.1:8765\/api\/v1\/papers$/);
      expect((init.headers as Record<string, string>)['X-ROS-Token']).toBe('test-run-token');
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });

  it('never exposes the runtime token in URLs or error messages', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(async () => jsonResponse(500, { detail: 'boom' })),
    );
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {
      invoke: vi.fn(async () => ({ baseUrl: 'http://127.0.0.1:8774', token: 'secret-token' })),
    };
    try {
      vi.resetModules();
      const { apiRequest: freshApiRequest, ApiError: FreshApiError } = await import('./client');
      const error = await freshApiRequest('/papers').catch((reason: unknown) => reason);
      expect(error).toBeInstanceOf(FreshApiError);
      expect((error as ApiError).message).not.toContain('secret-token');
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });
});

describe('apiFetch', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it('sends the per-run token and the supervisor origin in packaged builds', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementation(async () => new Response('png-bytes', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {
      invoke: vi.fn(
        async () => ({ baseUrl: 'http://127.0.0.1:8770/', token: 'asset-run-token' }),
      ),
    };
    try {
      vi.resetModules();
      const { apiFetch: freshApiFetch } = await import('./client');
      const response = await freshApiFetch('/documents/1/visual-assets/2/content');
      expect(response.status).toBe(200);
      const [calledUrl, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      // Trailing slashes in the supervisor baseUrl are normalised.
      expect(calledUrl).toBe('http://127.0.0.1:8770/api/v1/documents/1/visual-assets/2/content');
      expect((init.headers as Record<string, string>)['X-ROS-Token']).toBe('asset-run-token');
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });

  it('fails explicitly in packaged builds when the runtime config is unavailable', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {};
    try {
      vi.resetModules();
      const { apiFetch: freshApiFetch } = await import('./client');
      await expect(freshApiFetch('/anything')).rejects.toMatchObject({
        name: 'ApiError',
        status: null,
      });
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });
});

describe('healthUrl', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it('follows the same-origin path in browser/dev mode', async () => {
    vi.stubEnv('DEV', true);
    vi.stubEnv('VITE_API_BASE_URL', '');
    vi.resetModules();
    const { healthUrl: freshHealthUrl } = await import('./client');
    await expect(freshHealthUrl()).resolves.toBe('/health');
  });

  it('uses the supervisor origin in packaged builds', async () => {
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {
      invoke: vi.fn(async () => ({ baseUrl: 'http://127.0.0.1:8766', token: 't' })),
    };
    try {
      vi.resetModules();
      const { healthUrl: freshHealthUrl } = await import('./client');
      await expect(freshHealthUrl()).resolves.toBe('http://127.0.0.1:8766/health');
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });

  it('returns null in packaged builds while the runtime config is unavailable', async () => {
    vi.stubEnv('DEV', false);
    const windowWithTauri = window as unknown as Record<string, unknown>;
    windowWithTauri.__TAURI_INTERNALS__ = {};
    try {
      vi.resetModules();
      const { healthUrl: freshHealthUrl } = await import('./client');
      await expect(freshHealthUrl()).resolves.toBeNull();
    } finally {
      delete windowWithTauri.__TAURI_INTERNALS__;
    }
  });
});
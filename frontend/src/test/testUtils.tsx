import { render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';
import type { ReactElement, ReactNode } from 'react';
import type { RenderOptions } from '@testing-library/react';

/** Fresh query client with disabled retries for deterministic tests. */
export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
}

interface ProviderRenderOptions extends Omit<RenderOptions, 'wrapper'> {
  route?: string;
}

/** Render UI inside QueryClientProvider + MemoryRouter (default route "/"). */
export function renderWithProviders(ui: ReactElement, options: ProviderRenderOptions = {}) {
  const { route = '/', ...renderOptions } = options;
  const queryClient = createTestQueryClient();

  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>
      </QueryClientProvider>
    );
  }

  return { queryClient, ...render(ui, { wrapper: Wrapper, ...renderOptions }) };
}

/** Build a JSON Response-like object for mocked fetch calls. */
export function mockJsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** Route a mocked fetch by URL substring; factories also see method/init. */
export function mockFetchRoutes(
  routes: Array<{
    match: RegExp;
    response: Response | ((input: string | URL | Request, init?: RequestInit) => Response);
  }>,
) {
  return vi.fn().mockImplementation(async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const route = routes.find((candidate) => candidate.match.test(url));
    if (!route) {
      throw new Error(`Unexpected fetch call: ${url}`);
    }
    return typeof route.response === 'function'
      ? route.response(input, init)
      : route.response.clone();
  });
}
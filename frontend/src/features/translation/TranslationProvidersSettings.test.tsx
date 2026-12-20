import { afterEach, describe, expect, it, vi } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { TranslationProvidersSettings } from './TranslationProvidersSettings';
import { mockFetchRoutes, mockJsonResponse, renderWithProviders } from '../../test/testUtils';
import type { ProviderSettingsView } from '../../types/api';

function providerView(
  overrides: Partial<ProviderSettingsView> & { provider_name: string },
): ProviderSettingsView {
  return {
    provider_version: '1.0.0',
    configured: false,
    is_active: false,
    base_url: null,
    default_model_name: null,
    timeout_seconds: null,
    api_key_set: false,
    created_at: null,
    updated_at: null,
    ...overrides,
  };
}

const configuredOpenai = providerView({
  provider_name: 'openai_compatible',
  configured: true,
  is_active: true,
  base_url: 'https://api.example.com/v1',
  default_model_name: 'gpt-4o-mini',
  timeout_seconds: 30,
  api_key_set: true,
});

const unconfiguredLocal = providerView({ provider_name: 'local_llama' });

const listBody = {
  active_provider: 'openai_compatible',
  providers: [configuredOpenai, unconfiguredLocal],
};

const listRoute = {
  match: /\/documents\/translation\/providers$/,
  response: mockJsonResponse(200, listBody),
};

const openaiConfigRoute = {
  match: /\/openai_compatible\/config$/,
  response: (_input: string | URL | Request, init?: RequestInit) =>
    init?.method === 'DELETE'
      ? new Response(null, { status: 204 })
      : mockJsonResponse(200, configuredOpenai),
};

const activateRoute = {
  match: /\/openai_compatible\/activate$/,
  response: mockJsonResponse(200, configuredOpenai),
};

function testRoute(result: 'success' | 'unauthorized') {
  return {
    match: /\/openai_compatible\/test-connection$/,
    response: mockJsonResponse(200, {
      provider_name: 'openai_compatible',
      ok: result === 'success',
      result,
      message:
        result === 'success'
          ? 'the provider endpoint answered successfully'
          : 'the provider rejected the credentials (HTTP 401/403)',
    }),
  };
}

async function providerCard(name: string): Promise<HTMLElement> {
  const heading = await screen.findByRole('heading', { name });
  return heading.closest('section') as HTMLElement;
}

function callsWith(
  fetchMock: ReturnType<typeof mockFetchRoutes>,
  fragment: string,
  method?: string,
) {
  return fetchMock.mock.calls.filter(
    ([url, init]) =>
      String(url).includes(fragment) && (method === undefined || init?.method === method),
  );
}

function jsonBodyOf(call: unknown[]): Record<string, unknown> {
  const init = call[1] as RequestInit | undefined;
  return JSON.parse(String(init?.body)) as Record<string, unknown>;
}

describe('TranslationProvidersSettings', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function setup(extraRoutes: Parameters<typeof mockFetchRoutes>[0] = []) {
    const fetchMock = mockFetchRoutes([listRoute, ...extraRoutes]);
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  it('lists both providers with active, configured and api-key state badges', async () => {
    setup();
    renderWithProviders(<TranslationProvidersSettings />);

    expect(await screen.findByText('OpenAI-совместимый API')).toBeInTheDocument();
    expect(screen.getByText('Локальный Llama.cpp')).toBeInTheDocument();
    expect(screen.getByText('Активный провайдер: OpenAI-совместимый API')).toBeInTheDocument();
    expect(screen.getByText('Активен')).toBeInTheDocument();
    expect(screen.getByText('Настроен')).toBeInTheDocument();
    expect(screen.getByText('Не настроен')).toBeInTheDocument();
    expect(screen.getByText('API-ключ сохранён')).toBeInTheDocument();
  });

  it('pre-fills non-secret fields but never displays the stored API key', async () => {
    setup();
    renderWithProviders(<TranslationProvidersSettings />);

    await screen.findByText('OpenAI-совместимый API');
    const card = await providerCard('OpenAI-совместимый API');
    expect(within(card).getByLabelText('Base URL')).toHaveValue('https://api.example.com/v1');
    expect(within(card).getByLabelText('Модель')).toHaveValue('gpt-4o-mini');
    expect(within(card).getByLabelText('Timeout (секунды)')).toHaveValue(30);
    const keyInput = within(card).getByLabelText('API-ключ') as HTMLInputElement;
    expect(keyInput.type).toBe('password');
    expect(keyInput.value).toBe('');
  });

  it('saves the openai-compatible configuration including a new API key', async () => {
    const fetchMock = setup([openaiConfigRoute]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.type(await within(card).findByLabelText('API-ключ'), 'sk-test-123');
    await user.click(within(card).getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByText('Настройки сохранены.')).toBeInTheDocument();
    const putCalls = callsWith(fetchMock, '/openai_compatible/config', 'PUT');
    expect(putCalls).toHaveLength(1);
    expect(jsonBodyOf(putCalls[0])).toEqual({
      base_url: 'https://api.example.com/v1',
      default_model_name: 'gpt-4o-mini',
      timeout_seconds: 30,
      api_key: 'sk-test-123',
    });
  });

  it('preserves the stored API key when the key field is left empty', async () => {
    const fetchMock = setup([openaiConfigRoute]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByText('Настройки сохранены.')).toBeInTheDocument();
    const putCalls = callsWith(fetchMock, '/openai_compatible/config', 'PUT');
    expect(putCalls).toHaveLength(1);
    const body = jsonBodyOf(putCalls[0]);
    expect(body).not.toHaveProperty('api_key');
    expect(body.base_url).toBe('https://api.example.com/v1');
  });

  it('probes a candidate configuration on test connection without saving', async () => {
    const fetchMock = setup([testRoute('success')]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Проверить соединение' }));

    expect(
      await screen.findByText(/Проверка соединения: соединение установлено\./),
    ).toBeInTheDocument();
    const testCalls = callsWith(fetchMock, '/openai_compatible/test-connection', 'POST');
    expect(testCalls).toHaveLength(1);
    expect(jsonBodyOf(testCalls[0])).toEqual({
      base_url: 'https://api.example.com/v1',
      timeout_seconds: 30,
    });
    // Nothing is persisted by the probe.
    expect(callsWith(fetchMock, '/openai_compatible/config', 'PUT')).toHaveLength(0);
  });

  it('surfaces a rejected-credentials probe result as an error', async () => {
    setup([testRoute('unauthorized')]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Проверить соединение' }));

    expect(
      await screen.findByText(/провайдер отклонил учётные данные \(401\/403\)/),
    ).toBeInTheDocument();
  });

  it('activates a configured provider', async () => {
    const fetchMock = setup([activateRoute]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Активировать' }));

    expect(await screen.findByText('Провайдер активирован.')).toBeInTheDocument();
    expect(callsWith(fetchMock, '/openai_compatible/activate', 'POST')).toHaveLength(1);
  });

  it('disables activate and delete for an unconfigured provider', async () => {
    setup();
    renderWithProviders(<TranslationProvidersSettings />);

    expect(await screen.findByText('Локальный Llama.cpp')).toBeInTheDocument();
    const card = await providerCard('Локальный Llama.cpp');
    expect(within(card).getByRole('button', { name: 'Активировать' })).toBeDisabled();
    expect(within(card).getByRole('button', { name: 'Удалить' })).toBeDisabled();
  });

  it('saves the local provider with timeout only, without endpoints or keys', async () => {
    const fetchMock = mockFetchRoutes([
      listRoute,
      { match: /\/local_llama\/config$/, response: mockJsonResponse(200, unconfiguredLocal) },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('Локальный Llama.cpp');
    const timeoutInput = await within(card).findByLabelText('Timeout (секунды)');
    await user.clear(timeoutInput);
    await user.type(timeoutInput, '45');
    await user.click(within(card).getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByText('Настройки сохранены.')).toBeInTheDocument();
    const putCalls = callsWith(fetchMock, '/local_llama/config', 'PUT');
    expect(putCalls).toHaveLength(1);
    expect(jsonBodyOf(putCalls[0])).toEqual({ timeout_seconds: 45 });
  });

  it('deletes the configuration and reports success', async () => {
    const fetchMock = setup([openaiConfigRoute]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Удалить' }));

    expect(await screen.findByText('Настройки провайдера удалены.')).toBeInTheDocument();
    expect(callsWith(fetchMock, '/openai_compatible/config', 'DELETE')).toHaveLength(1);
  });

  it('explains HTTP 409 when deleting an active or in-use provider', async () => {
    setup([
      {
        match: /\/openai_compatible\/config$/,
        response: mockJsonResponse(409, {
          detail: 'The settings of the currently active translation provider cannot be deleted.',
        }),
      },
    ]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Удалить' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Удаление невозможно');
  });

  it('shows a backend validation error when saving fails', async () => {
    setup([
      {
        match: /\/openai_compatible\/config$/,
        response: mockJsonResponse(422, { detail: 'Invalid translation provider settings.' }),
      },
    ]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    await user.click(within(card).getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Некорректные данные запроса.');
  });

  it('rejects an out-of-range timeout before sending anything', async () => {
    const fetchMock = setup([openaiConfigRoute]);
    const user = userEvent.setup();
    renderWithProviders(<TranslationProvidersSettings />);

    const card = await providerCard('OpenAI-совместимый API');
    const timeoutInput = within(card).getByLabelText('Timeout (секунды)');
    await user.clear(timeoutInput);
    await user.type(timeoutInput, '9999');
    await user.click(within(card).getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Timeout должен быть числом');
    expect(callsWith(fetchMock, '/openai_compatible/config', 'PUT')).toHaveLength(0);
  });

  it('shows a list error with an explicit refresh action', async () => {
    const fetchMock = mockFetchRoutes([
      {
        match: /\/documents\/translation\/providers$/,
        response: mockJsonResponse(500, { detail: 'boom' }),
      },
    ]);
    vi.stubGlobal('fetch', fetchMock);
    renderWithProviders(<TranslationProvidersSettings />);

    expect(await screen.findByText('Ошибка запроса (HTTP 500). boom')).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Обновить список' }));
    // The refresh re-issues the listing request.
    await vi.waitFor(() => {
      expect(callsWith(fetchMock, '/documents/translation/providers')).toHaveLength(2);
    });
  });
});
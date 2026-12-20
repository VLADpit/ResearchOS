import { useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { Badge } from '../../components/Badge';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { Input } from '../../components/Input';
import { Spinner } from '../../components/Spinner';
import {
  useActivateProvider,
  useDeleteProviderSettings,
  useProviderSettings,
  useSaveProviderSettings,
  useTestProviderConnection,
} from '../../hooks/useProviderSettings';
import type {
  ProviderSettingsUpsertRequest,
  ProviderSettingsView,
  TestConnectionRequest,
  TestConnectionResult,
} from '../../types/api';
import { LOCAL_LLAMA_MODEL_NAME } from '../../types/api';

/** Display names of the fixed provider registry (backend `KNOWN_PROVIDER_NAMES`). */
const PROVIDER_LABELS: Readonly<Record<string, string>> = {
  openai_compatible: 'OpenAI-совместимый API',
  local_llama: 'Локальный Llama.cpp',
};

/** Russian labels of the stable test-connection result codes. */
const TEST_RESULT_LABELS: Readonly<Record<TestConnectionResult, string>> = {
  success: 'соединение установлено',
  unauthorized: 'провайдер отклонил учётные данные (401/403)',
  unreachable: 'провайдер недоступен',
  timeout: 'превышено время ожидания',
  unexpected_status: 'неожиданный ответ провайдера',
  disabled: 'локальный перевод отключён (LOCAL_TRANSLATION_ENABLED=false)',
};

/** Backend default per-request timeout for provider settings. */
const DEFAULT_TIMEOUT_SECONDS = 60;

/** Inline status message shown after one provider action. */
interface StatusMessage {
  kind: 'success' | 'error';
  text: string;
}

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return 'Неизвестная ошибка.';
}

/** Parse the timeout input; null when outside the backend `(0, 3600]` bound. */
function parseTimeout(raw: string): number | null {
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0 || value > 3600) {
    return null;
  }
  return value;
}

const TIMEOUT_ERROR_TEXT = 'Timeout должен быть числом больше 0 и не больше 3600 секунд.';

/**
 * Settings editor of one translation provider (Task T4.3). The stored API
 * key is never displayed: the key input starts empty and an empty key on
 * save preserves the stored key server-side. `local_llama` pins its model
 * and rejects user-supplied endpoints/keys, so those fields are not offered.
 */
function ProviderSettingsCard({ view }: { view: ProviderSettingsView }) {
  const isLocal = view.provider_name === 'local_llama';
  const [baseUrl, setBaseUrl] = useState(view.base_url ?? '');
  const [model, setModel] = useState(view.default_model_name ?? '');
  const [timeout, setTimeoutSeconds] = useState(
    String(view.timeout_seconds ?? DEFAULT_TIMEOUT_SECONDS),
  );
  const [apiKey, setApiKey] = useState('');
  const [status, setStatus] = useState<StatusMessage | null>(null);

  const save = useSaveProviderSettings();
  const activate = useActivateProvider();
  const remove = useDeleteProviderSettings();
  const test = useTestProviderConnection();

  // Re-seed the form whenever the server state changes (initial load,
  // invalidation after a mutation); the API key field always stays empty.
  useEffect(() => {
    setBaseUrl(view.base_url ?? '');
    setModel(view.default_model_name ?? '');
    setTimeoutSeconds(String(view.timeout_seconds ?? DEFAULT_TIMEOUT_SECONDS));
    setApiKey('');
    setStatus(null);
  }, [view]);

  const handleSave = () => {
    setStatus(null);
    const timeoutSeconds = parseTimeout(timeout);
    if (timeoutSeconds === null) {
      setStatus({ kind: 'error', text: TIMEOUT_ERROR_TEXT });
      return;
    }
    if (isLocal) {
      // local_llama accepts timeout only: endpoints and keys are rejected.
      save.mutate(
        { providerName: view.provider_name, body: { timeout_seconds: timeoutSeconds } },
        {
          onSuccess: () => setStatus({ kind: 'success', text: 'Настройки сохранены.' }),
          onError: (error) => setStatus({ kind: 'error', text: errorMessage(error) }),
        },
      );
      return;
    }
    const trimmedUrl = baseUrl.trim();
    const trimmedModel = model.trim();
    if (trimmedUrl === '' || trimmedModel === '') {
      setStatus({
        kind: 'error',
        text: 'Для OpenAI-совместимого провайдера укажите Base URL и модель.',
      });
      return;
    }
    const body: ProviderSettingsUpsertRequest = {
      base_url: trimmedUrl,
      default_model_name: trimmedModel,
      timeout_seconds: timeoutSeconds,
    };
    // An omitted key preserves the stored one; an empty field never clears it.
    if (apiKey.trim() !== '') {
      body.api_key = apiKey.trim();
    }
    save.mutate(
      { providerName: view.provider_name, body },
      {
        onSuccess: () => setStatus({ kind: 'success', text: 'Настройки сохранены.' }),
        onError: (error) => setStatus({ kind: 'error', text: errorMessage(error) }),
      },
    );
  };

  const handleTest = () => {
    setStatus(null);
    const timeoutSeconds = parseTimeout(timeout);
    if (timeoutSeconds === null) {
      setStatus({ kind: 'error', text: TIMEOUT_ERROR_TEXT });
      return;
    }
    const body: TestConnectionRequest = { timeout_seconds: timeoutSeconds };
    if (!isLocal) {
      const trimmedUrl = baseUrl.trim();
      if (trimmedUrl !== '') {
        body.base_url = trimmedUrl;
      } else if (!view.configured) {
        setStatus({
          kind: 'error',
          text: 'Укажите Base URL или сначала сохраните настройки провайдера.',
        });
        return;
      }
      if (apiKey.trim() !== '') {
        body.api_key = apiKey.trim();
      }
    }
    test.mutate(
      { providerName: view.provider_name, body },
      {
        onSuccess: (result) => {
          setStatus({
            kind: result.ok ? 'success' : 'error',
            text: `Проверка соединения: ${TEST_RESULT_LABELS[result.result]}. ${result.message}`,
          });
        },
        onError: (error) => setStatus({ kind: 'error', text: errorMessage(error) }),
      },
    );
  };

  const handleActivate = () => {
    setStatus(null);
    activate.mutate(view.provider_name, {
      onSuccess: () => setStatus({ kind: 'success', text: 'Провайдер активирован.' }),
      onError: (error) => setStatus({ kind: 'error', text: errorMessage(error) }),
    });
  };

  const handleDelete = () => {
    setStatus(null);
    remove.mutate(view.provider_name, {
      onSuccess: () => setStatus({ kind: 'success', text: 'Настройки провайдера удалены.' }),
      onError: (error) =>
        setStatus({
          kind: 'error',
          text:
            error instanceof ApiError && error.status === 409
              ? 'Удаление невозможно: провайдер активен или есть незавершённые переводы, ссылающиеся на его настройки.'
              : errorMessage(error),
        }),
    });
  };

  return (
    <Card variant="sunken" title={PROVIDER_LABELS[view.provider_name] ?? view.provider_name}>
      <div className="settings-section">
        <div className="settings-row">
          <div className="card__actions">
            <Badge tone={view.is_active ? 'success' : 'neutral'}>
              {view.is_active ? 'Активен' : 'Не активен'}
            </Badge>
            <Badge tone={view.configured ? 'info' : 'neutral'}>
              {view.configured ? 'Настроен' : 'Не настроен'}
            </Badge>
            {!isLocal ? (
              <Badge tone={view.api_key_set ? 'info' : 'warning'}>
                {view.api_key_set ? 'API-ключ сохранён' : 'API-ключ не задан'}
              </Badge>
            ) : null}
          </div>
          <span className="settings-row__value">v{view.provider_version}</span>
        </div>

        {isLocal ? (
          <>
            <div className="settings-row">
              <span className="settings-row__label">Модель</span>
              <span className="settings-row__value">{LOCAL_LLAMA_MODEL_NAME}</span>
            </div>
            <p className="settings-row__value">
              Адрес сервера и модель фиксированы локальной конфигурацией (loopback); Base URL и
              API-ключ для этого провайдера не задаются.
            </p>
          </>
        ) : (
          <>
            <Input
              label="Base URL"
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              placeholder="https://api.provider.com/v1"
            />
            <Input
              label="Модель"
              value={model}
              onChange={(event) => setModel(event.target.value)}
              placeholder="gpt-4o-mini"
            />
            <Input
              label="API-ключ"
              type="password"
              autoComplete="new-password"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              hint={
                view.api_key_set
                  ? 'Сохранённый ключ скрыт. Оставьте поле пустым, чтобы сохранить существующий ключ.'
                  : 'Ключ хранится в зашифрованном виде на backend.'
              }
            />
          </>
        )}

        <Input
          label="Timeout (секунды)"
          type="number"
          min={1}
          max={3600}
          step="any"
          value={timeout}
          onChange={(event) => setTimeoutSeconds(event.target.value)}
        />

        {status ? (
          status.kind === 'error' ? (
            <div className="error-panel" role="alert">
              <p className="error-panel__text">{status.text}</p>
            </div>
          ) : (
            <p className="settings-row__value" role="status">
              {status.text}
            </p>
          )
        ) : null}

        <div className="card__actions">
          <Button variant="primary" loading={save.isPending} onClick={handleSave}>
            Сохранить
          </Button>
          <Button loading={test.isPending} onClick={handleTest}>
            Проверить соединение
          </Button>
          <Button loading={activate.isPending} disabled={!view.configured} onClick={handleActivate}>
            Активировать
          </Button>
          <Button
            variant="danger"
            loading={remove.isPending}
            disabled={!view.configured}
            onClick={handleDelete}
          >
            Удалить
          </Button>
        </div>
      </div>
    </Card>
  );
}

/**
 * Translation provider settings section of the Settings page (Task T4.3):
 * lists the fixed two-provider registry, edits openai-compatible settings,
 * configures local_llama within its backend constraints, and offers save /
 * test-without-save / activate / delete actions. Only real backend state is
 * shown — nothing is simulated.
 */
export function TranslationProvidersSettings() {
  const { data, isPending, isError, error, refetch } = useProviderSettings();

  return (
    <Card title="Провайдеры перевода">
      <div className="settings-section">
        {data ? (
          <p className="settings-row__value">
            {data.active_provider
              ? `Активный провайдер: ${PROVIDER_LABELS[data.active_provider] ?? data.active_provider}`
              : 'Активный провайдер не выбран.'}
          </p>
        ) : null}
        {isPending ? <Spinner label="Загрузка провайдеров…" /> : null}
        {isError ? (
          <div className="error-panel" role="alert">
            <p className="error-panel__text">{errorMessage(error)}</p>
            <button type="button" className="btn btn--secondary" onClick={() => void refetch()}>
              Обновить список
            </button>
          </div>
        ) : null}
        {data?.providers.map((view) => (
          <ProviderSettingsCard key={view.provider_name} view={view} />
        ))}
      </div>
    </Card>
  );
}
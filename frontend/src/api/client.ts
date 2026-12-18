/**
 * Unified API client for the ResearchOS backend.
 *
 * The backend origin is never hardcoded: in development `VITE_API_BASE_URL`
 * is empty and requests go through the Vite proxy to `/api/...` on the same
 * origin; in production builds `VITE_API_BASE_URL` provides the origin.
 * No credentials or secrets are stored on the frontend.
 */

export class ApiError extends Error {
  /** HTTP status code, or `null` for network-level failures. */
  readonly status: number | null;

  constructor(status: number | null, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

function isTauriRuntime(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

/**
 * Default backend origin for packaged desktop builds: the backend runs as a
 * separate local process at 127.0.0.1. The Vite dev proxy only exists in
 * browser/dev-server mode, so the packaged app must use an absolute origin.
 * Override it with `VITE_API_BASE_URL` at build time when needed.
 */
const TAURI_BACKEND_ORIGIN = 'http://127.0.0.1:8000';

function resolveBaseUrl(): string {
  const raw = import.meta.env.VITE_API_BASE_URL;
  if (typeof raw === 'string' && raw.trim() !== '') {
    return raw.trim().replace(/\/+$/, '');
  }
  // Packaged desktop build: the WebView origin is tauri:// (or
  // http://tauri.localhost), where same-origin `/api` requests would target
  // a static asset host with no backend, so an absolute origin is required.
  // In Tauri *dev* the window loads the Vite dev server origin, so
  // same-origin `/api` goes through the Vite dev proxy just like in a
  // browser; bypassing the proxy there would needlessly require CORS.
  if (isTauriRuntime() && !import.meta.env.DEV) {
    return TAURI_BACKEND_ORIGIN;
  }
  return '';
}

const API_PREFIX = '/api/v1';

/**
 * Runtime configuration provided by the Tauri backend supervisor (Task
 * 07.5-E1): the ephemeral loopback origin of the packaged backend and the
 * per-run API token that gates /api/v1 requests. Only available in packaged
 * desktop builds; browser/dev mode keeps the proxy-based behaviour.
 */
interface RuntimeConfig {
  baseUrl: string;
  token: string;
}

interface TauriInternals {
  invoke?: (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;
}

let runtimeConfigPromise: Promise<RuntimeConfig | null> | null = null;
let resolvedRuntimeConfig: RuntimeConfig | null = null;

function tauriInvoke<T>(cmd: string): Promise<T> {
  const internals = (window as unknown as { __TAURI_INTERNALS__?: TauriInternals })
    .__TAURI_INTERNALS__;
  if (!internals || typeof internals.invoke !== 'function') {
    return Promise.reject(new Error('Tauri IPC is not available'));
  }
  return internals.invoke(cmd) as Promise<T>;
}

/**
 * Loads (and caches) the supervisor runtime configuration. Returns null in
 * browser/dev mode and when the IPC call fails, so the client degrades to
 * the historical behaviour instead of crashing.
 */
function loadRuntimeConfig(): Promise<RuntimeConfig | null> {
  if (!isTauriRuntime() || import.meta.env.DEV) {
    return Promise.resolve(null);
  }
  if (!runtimeConfigPromise) {
    runtimeConfigPromise = tauriInvoke<RuntimeConfig>('get_runtime_config').then((config) => {
      resolvedRuntimeConfig = config;
      return config;
    });
  }
  return runtimeConfigPromise.catch(() => {
    // Allow a retry on the next request: the supervisor may still be
    // starting, or a transient IPC failure may recover.
    runtimeConfigPromise = null;
    return null;
  });
}

/**
 * Full URL for an API path using the same origin resolution as `apiRequest`.
 * Needed by non-JSON consumers (e.g. visual asset content fetched as a Blob
 * for Tauri-safe `blob:` URLs instead of a cross-origin `<img src>`).
 * Uses the cached supervisor runtime origin when it is already known.
 */
export function apiUrl(path: string): string {
  const base = resolvedRuntimeConfig
    ? resolvedRuntimeConfig.baseUrl.replace(/\/+$/, '')
    : resolveBaseUrl();
  return `${base}${API_PREFIX}${path}`;
}

/** Stable Russian messages for the backend status codes used by this API. */
const STATUS_MESSAGES: Readonly<Record<number, string>> = {
  404: 'Запрашиваемый ресурс не найден.',
  409: 'Конфликт: такой ресурс уже существует.',
  413: 'Файл превышает допустимый размер (50 МиБ).',
  415: 'Файл не является PDF.',
  422: 'Некорректные данные запроса.',
  502: 'Внешний провайдер недоступен: запрос не выполнен.',
  503: 'Сервис временно недоступен. Попробуйте позже.',
};

function extractDetail(body: unknown): string | null {
  if (
    typeof body === 'object' &&
    body !== null &&
    'detail' in body &&
    typeof (body as { detail: unknown }).detail === 'string'
  ) {
    return (body as { detail: string }).detail;
  }
  return null;
}

function buildErrorMessage(status: number, detail: string | null): string {
  const base = STATUS_MESSAGES[status] ?? `Ошибка запроса (HTTP ${status}).`;
  return detail ? `${base} ${detail}` : base;
}

async function parseBody(response: Response): Promise<unknown> {
  const contentType = response.headers.get('content-type') ?? '';
  if (!contentType.includes('application/json')) {
    return null;
  }
  try {
    return await response.json();
  } catch {
    return null;
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  /** JSON-serializable body; omit for multipart uploads. */
  json?: unknown;
  /** Pre-built body (e.g. FormData); mutually exclusive with `json`. */
  body?: BodyInit;
  signal?: AbortSignal;
}

/**
 * Perform a request against the ResearchOS API and return the parsed JSON
 * payload. Throws `ApiError` with a stable, user-safe message for HTTP and
 * network failures. Never exposes stack traces or internal server details
 * beyond the backend-provided `detail` string.
 */
export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', json, body, signal } = options;

  // Packaged desktop builds resolve the backend origin and the per-run API
  // token from the Tauri supervisor; everything else keeps the historical
  // same-origin/fallback behaviour.
  const runtime = await loadRuntimeConfig();
  const baseUrl = runtime ? runtime.baseUrl.replace(/\/+$/, '') : resolveBaseUrl();
  const headers: Record<string, string> = {};
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  if (runtime) {
    headers['X-ROS-Token'] = runtime.token;
  }

  let response: Response;
  try {
    response = await fetch(`${baseUrl}${API_PREFIX}${path}`, {
      method,
      headers: Object.keys(headers).length > 0 ? headers : undefined,
      body: json !== undefined ? JSON.stringify(json) : body,
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw error;
    }
    throw new ApiError(null, 'Не удалось подключиться к серверу. Проверьте, что backend запущен.');
  }

  if (!response.ok) {
    const parsed = await parseBody(response);
    throw new ApiError(response.status, buildErrorMessage(response.status, extractDetail(parsed)));
  }

  // 204 and other empty responses parse to null.
  if (response.status === 204) {
    return null as T;
  }
  return (await response.json()) as T;
}
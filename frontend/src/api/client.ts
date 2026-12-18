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
 * Same-origin base for browser and Tauri dev modes: `/api` and `/health` go
 * through the Vite dev proxy. An explicit `VITE_API_BASE_URL` overrides it.
 * Packaged desktop builds never use this path: their backend origin is the
 * ephemeral loopback port from the fixed 8765-8774 range reported by the
 * supervisor (`get_runtime_config`), which is exactly what the CSP
 * `connect-src` list allows in `tauri.conf.json`. A hardcoded fallback
 * origin here would desynchronise from that list and be blocked by the
 * WebView (Task 07.6.2).
 */
function resolveBaseUrl(): string {
  const raw = import.meta.env.VITE_API_BASE_URL;
  if (typeof raw === 'string' && raw.trim() !== '') {
    return raw.trim().replace(/\/+$/, '');
  }
  return '';
}

function stripTrailingSlashes(url: string): string {
  return url.replace(/\/+$/, '');
}

function isPackagedTauri(): boolean {
  return isTauriRuntime() && !import.meta.env.DEV;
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
 * browser/dev mode and when the IPC call fails (the failure cache is reset
 * so the next request retries instead of crashing).
 */
function loadRuntimeConfig(): Promise<RuntimeConfig | null> {
  if (!isTauriRuntime() || import.meta.env.DEV) {
    return Promise.resolve(null);
  }
  if (!runtimeConfigPromise) {
    runtimeConfigPromise = tauriInvoke<RuntimeConfig>('get_runtime_config');
  }
  return runtimeConfigPromise.catch(() => {
    // Allow a retry on the next request: the supervisor may still be
    // starting, or a transient IPC failure may recover.
    runtimeConfigPromise = null;
    return null;
  });
}

interface RequestTarget {
  origin: string;
  token: string | null;
}

/** User-safe message when the packaged-build runtime origin is unknown. */
const BACKEND_NOT_READY_MESSAGE =
  'Backend не готов. Перезапустите приложение, если ошибка повторяется.';

/**
 * Resolves the backend request target for packaged desktop builds: the
 * supervisor runtime origin plus the per-run API token. Returns null when
 * the runtime configuration is unavailable, so callers fail with an explicit
 * error instead of falling back to a hardcoded origin that the CSP
 * `connect-src` list would block (Task 07.6.2).
 */
async function resolveRequestTarget(): Promise<RequestTarget | null> {
  if (isPackagedTauri()) {
    const config = await loadRuntimeConfig();
    return config
      ? { origin: stripTrailingSlashes(config.baseUrl), token: config.token }
      : null;
  }
  return { origin: resolveBaseUrl(), token: null };
}

/**
 * Perform a request against the versioned API and return the raw `Response`
 * (no JSON parsing). Uses the same origin resolution and per-run token
 * propagation as `apiRequest`, so token-gated endpoints such as visual asset
 * content keep working in packaged builds. Abort errors are rethrown
 * unchanged; network failures map to a network-level `ApiError`.
 */
export async function apiFetch(
  path: string,
  options: { signal?: AbortSignal } = {},
): Promise<Response> {
  const target = await resolveRequestTarget();
  if (!target) {
    throw new ApiError(null, BACKEND_NOT_READY_MESSAGE);
  }
  const headers: Record<string, string> = {};
  if (target.token) {
    headers['X-ROS-Token'] = target.token;
  }
  try {
    return await fetch(`${target.origin}${API_PREFIX}${path}`, {
      headers: Object.keys(headers).length > 0 ? headers : undefined,
      signal: options.signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw error;
    }
    throw new ApiError(null, 'Не удалось подключиться к серверу. Проверьте, что backend запущен.');
  }
}

/**
 * URL of the backend liveness endpoint (`/health`, outside the versioned API
 * prefix). Same origin resolution as `apiRequest`, so the sidebar indicator
 * and the Settings page probe the same backend the API client talks to.
 * Returns null in packaged builds while the supervisor runtime configuration
 * is unavailable: the caller then reports "unavailable" instead of probing a
 * hardcoded origin that the CSP would block (Task 07.6.2).
 */
export async function healthUrl(): Promise<string | null> {
  if (isPackagedTauri()) {
    const config = await loadRuntimeConfig();
    return config ? `${stripTrailingSlashes(config.baseUrl)}/health` : null;
  }
  return `${resolveBaseUrl()}/health`;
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
  // same-origin/proxy behaviour.
  const target = await resolveRequestTarget();
  if (!target) {
    throw new ApiError(null, BACKEND_NOT_READY_MESSAGE);
  }
  const headers: Record<string, string> = {};
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  if (target.token) {
    headers['X-ROS-Token'] = target.token;
  }

  let response: Response;
  try {
    response = await fetch(`${target.origin}${API_PREFIX}${path}`, {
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
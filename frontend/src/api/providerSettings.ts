import { apiRequest } from './client';
import type {
  ProviderSettingsListResponse,
  ProviderSettingsUpsertRequest,
  ProviderSettingsView,
  TestConnectionRequest,
  TestConnectionResponse,
} from '../types/api';

/**
 * Client for the persisted translation provider settings API
 * (`researchos.documents.translation.settings_router`, Task T4.2-A/B).
 * Responses never carry key material: only the `api_key_set` flag.
 */

/** List every registered provider and which one is currently active. */
export function fetchProviderSettings(signal?: AbortSignal) {
  return apiRequest<ProviderSettingsListResponse>('/documents/translation/providers', { signal });
}

/** Create or fully replace one provider's settings (empty `api_key` keeps the stored key). */
export function upsertProviderSettings(
  providerName: string,
  body: ProviderSettingsUpsertRequest,
  signal?: AbortSignal,
) {
  return apiRequest<ProviderSettingsView>(
    `/documents/translation/providers/${encodeURIComponent(providerName)}/config`,
    { method: 'PUT', json: body, signal },
  );
}

/** Delete one provider's settings; HTTP 409 when it is active or in use. */
export function deleteProviderSettings(providerName: string, signal?: AbortSignal) {
  return apiRequest<null>(
    `/documents/translation/providers/${encodeURIComponent(providerName)}/config`,
    { method: 'DELETE', signal },
  );
}

/** Persist the active-provider choice used by fresh translation enqueues. */
export function activateProvider(providerName: string) {
  return apiRequest<ProviderSettingsView>(
    `/documents/translation/providers/${encodeURIComponent(providerName)}/activate`,
    { method: 'POST', json: {} },
  );
}

/**
 * Probe provider connectivity cheaply, without running a translation.
 * A body probes a candidate configuration **without saving it**; without a
 * body the stored configuration is probed.
 */
export function testProviderConnection(providerName: string, body?: TestConnectionRequest) {
  return apiRequest<TestConnectionResponse>(
    `/documents/translation/providers/${encodeURIComponent(providerName)}/test-connection`,
    { method: 'POST', json: body ?? {} },
  );
}
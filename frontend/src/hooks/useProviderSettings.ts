import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  activateProvider,
  deleteProviderSettings,
  fetchProviderSettings,
  testProviderConnection,
  upsertProviderSettings,
} from '../api/providerSettings';
import type {
  ProviderSettingsUpsertRequest,
  TestConnectionRequest,
} from '../types/api';

export const providerSettingsKeys = {
  all: ['translation', 'provider-settings'] as const,
};

/** Provider settings listing; refreshed after every settings mutation. */
export function useProviderSettings() {
  return useQuery({
    queryKey: providerSettingsKeys.all,
    queryFn: ({ signal }) => fetchProviderSettings(signal),
  });
}

/** Save (create or fully replace) one provider's settings. */
export function useSaveProviderSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ providerName, body }: { providerName: string; body: ProviderSettingsUpsertRequest }) =>
      upsertProviderSettings(providerName, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: providerSettingsKeys.all });
    },
  });
}

/** Persist the active-provider choice. */
export function useActivateProvider() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (providerName: string) => activateProvider(providerName),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: providerSettingsKeys.all });
    },
  });
}

/** Delete one provider's settings (409 when active or in use). */
export function useDeleteProviderSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (providerName: string) => deleteProviderSettings(providerName),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: providerSettingsKeys.all });
    },
  });
}

/** Connectivity probe; never persists anything, so no cache invalidation. */
export function useTestProviderConnection() {
  return useMutation({
    mutationFn: ({ providerName, body }: { providerName: string; body?: TestConnectionRequest }) =>
      testProviderConnection(providerName, body),
  });
}
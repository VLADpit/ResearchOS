import { apiRequest } from './client';
import type { OADiscoveryResponse } from '../types/api';

/** Discover Open Access PDF locations published for one paper. */
export function fetchOpenAccessCandidates(paperId: number, signal?: AbortSignal) {
  return apiRequest<OADiscoveryResponse>(`/papers/${paperId}/open-access`, { signal });
}
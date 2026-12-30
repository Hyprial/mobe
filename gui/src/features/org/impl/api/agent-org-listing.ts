import {
  accessRefusal,
  ClientError,
  DomainError,
  methodRefusal,
  TransportError,
  type MethodAccess,
  type MethodRefusal,
} from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { AgentOrgListResult } from '../../../../client/generated/types';

export type AgentOrgListingRow = AgentOrgListResult['orgs'][number];

type ListingFailure =
  | { readonly kind: 'other-device' }
  | { readonly kind: 'unavailable'; readonly refusal: MethodRefusal }
  | { readonly kind: 'error'; readonly retryable: boolean };

type ListingResult<T> = { readonly kind: 'ok'; readonly value: T } | ListingFailure;

export interface AgentOrgListingApi {
  list(agentId: string, signal: AbortSignal): Promise<ListingResult<readonly AgentOrgListingRow[]> | { readonly kind: 'not-visible' }>;
  setListed(agentId: string, spaceId: string, listed: boolean): Promise<ListingResult<AgentOrgListingRow> | { readonly kind: 'unknown' | 'refused' }>;
}

export type AgentOrgListingClient = { readonly agent?: { readonly org?: GeneratedClient['agent']['org'] } };

function failure(error: unknown): ListingFailure {
  const refusal = methodRefusal(error);
  if (refusal) return { kind: 'unavailable', refusal };
  if (error instanceof DomainError && error.code === 'AGENT_NOT_ON_THIS_DEVICE') {
    return { kind: 'other-device' };
  }
  const retryable = error instanceof DomainError
    ? error.code === 'ORG_ACTOR_TIMEOUT' || (typeof error.data === 'object' && error.data !== null && 'retryable' in error.data && error.data.retryable === true)
    : error instanceof TransportError && (error.kind === 'network' || error.kind === 'timeout' || error.kind === 'budget-exhausted');
  return { kind: 'error', retryable };
}

export function createAgentOrgListingApi(client: AgentOrgListingClient, access?: MethodAccess): AgentOrgListingApi | undefined {
  const org = client.agent?.org;
  if (!org || ['agent.org.list', 'agent.org.add', 'agent.org.remove'].some((method) => accessRefusal(access, method))) {
    return undefined;
  }
  return {
    async list(agentId, signal) {
      try {
        const result = await org.list({ name: agentId }, { signal });
        return { kind: 'ok', value: result.orgs };
      } catch (error) {
        if (error instanceof DomainError && error.code === 'AGENT_NOT_FOUND') return { kind: 'not-visible' };
        return failure(error);
      }
    },
    async setListed(agentId, spaceId, listed) {
      try {
        const change = listed ? org.add : org.remove;
        const result = await change({ name: agentId, org: spaceId });
        return { kind: 'ok', value: { org: result.org, spaceId: result.spaceId, listed: result.listed } };
      } catch (error) {
        if (error instanceof ClientError && error.dispatch === 'unknown') return { kind: 'unknown' };
        if (error instanceof DomainError && error.code === 'ORG_ACTOR_TIMEOUT') return { kind: 'unknown' };
        if (error instanceof DomainError && error.code === 'SERVICE_UNAVAILABLE'
          && typeof error.data === 'object' && error.data !== null && 'outcomeUnknown' in error.data
          && error.data.outcomeUnknown === true) return { kind: 'unknown' };
        if (error instanceof DomainError && (error.code === 'ORG_SPACE_NOT_JOINED' || error.code === 'AGENT_NOT_FOUND')) {
          return { kind: 'refused' };
        }
        return failure(error);
      }
    },
  };
}

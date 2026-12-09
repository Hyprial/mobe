/**
 * Decision record (critic-531, 2026-12-09):
 * - Extracted from live-source.ts into impl/request/ so impl/domain/ stays at 7
 *   direct files and live-source.ts stays well under 1000 lines (MINOR-3).
 * - ORG_ACTOR_TIMEOUT on org.address / org.request / org.request_policy.set is
 *   returned with unknown: true so UI renders warning status rather than danger
 *   failure alert (MAJOR-2).
 * - setRequestPolicy increments detailLoadGeneration on success and records
 *   the confirmed per-org boolean in confirmedPolicyByOrg so earlier in-flight
 *   loadOrgDetail/refresh responses cannot revert the switch and a detail load
 *   missing acceptRequests[org] does not regress to unknown (MAJOR-3).
 */
import { DomainError } from '../../../../client';
import type { OrgNetworkResult } from '../../../../client/generated/types';
import type { OrgRequestApi, OrgJoinOutcome } from '../api/org-request-api';
import type { OrgStore } from '../domain/context';
import { ORG_COPY, ORG_FAILURE_REASONS, ORG_POLICY_REASONS } from '../domain/copy';
import type { JoinStep, OrgGateway, OrgResult, OrgSummary } from '../domain/types';

type OrgFailure = Extract<OrgResult<never>, { readonly kind: 'failed' | 'unavailable' }>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function positiveMs(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value > 0
    ? Math.ceil(value)
    : undefined;
}

export function errorMetadata(error: unknown): {
  readonly requestId?: string;
  readonly retryAfterMs?: number;
} {
  if (!(error instanceof DomainError) || !isRecord(error.data)) return {};
  const requestId =
    typeof error.data.requestId === 'string' && error.data.requestId.length > 0
      ? error.data.requestId
      : undefined;
  const retryAfterMs = positiveMs(error.data.retryAfterMs);
  return {
    ...(requestId === undefined ? {} : { requestId }),
    ...(retryAfterMs === undefined ? {} : { retryAfterMs }),
  };
}

function actorTimeoutUnknown(error: unknown): OrgResult<never> | null {
  if (error instanceof DomainError && error.code === 'ORG_ACTOR_TIMEOUT') {
    return {
      kind: 'failed',
      code: 'ORG_ACTOR_TIMEOUT',
      message: ORG_FAILURE_REASONS.ORG_ACTOR_TIMEOUT,
      unknown: true,
    };
  }
  return null;
}

export function readAcceptRequests(
  org: string,
  network: OrgNetworkResult | null,
): boolean | null {
  const acceptRequestsMap = network?.acceptRequests;
  if (
    isRecord(acceptRequestsMap) &&
    Object.prototype.hasOwnProperty.call(acceptRequestsMap, org) &&
    typeof acceptRequestsMap[org] === 'boolean'
  ) {
    return acceptRequestsMap[org];
  }
  return null;
}

export function commitAcceptRequests(
  org: string,
  readValue: boolean | null,
  confirmedPolicyByOrg: Map<string, boolean>,
): boolean | null {
  if (readValue !== null) {
    confirmedPolicyByOrg.set(org, readValue);
    return readValue;
  }
  return confirmedPolicyByOrg.get(org) ?? null;
}

export function createOrgRequestActions(deps: {
  readonly api: OrgRequestApi;
  readonly store: OrgStore;
  readonly detailLoadGeneration: Map<string, number>;
  readonly confirmedPolicyByOrg: Map<string, boolean>;
  readonly failed: (error: unknown) => OrgFailure;
  readonly unknownOutcome: (error: unknown) => boolean;
  readonly unknownFailure: (error: unknown, message: string) => OrgResult<never>;
  readonly refresh: (orgId: string | null) => Promise<OrgResult>;
  readonly listedOrg: (fallback: OrgSummary) => OrgSummary;
}): Pick<Required<OrgGateway>, 'getOrgAddress' | 'requestJoin' | 'setRequestPolicy'> {
  const {
    api,
    store,
    detailLoadGeneration,
    confirmedPolicyByOrg,
    failed,
    unknownOutcome,
    unknownFailure,
    refresh,
    listedOrg,
  } = deps;

  function policyFailure(error: unknown): OrgFailure {
    if (error instanceof DomainError && ORG_POLICY_REASONS[error.code] !== undefined) {
      return {
        kind: 'failed',
        code: error.code,
        message: ORG_POLICY_REASONS[error.code],
        ...errorMetadata(error),
      };
    }
    return failed(error);
  }

  return {
    async getOrgAddress(orgId) {
      try {
        return { kind: 'ok', value: await api.address(orgId) };
      } catch (error) {
        const timeout = actorTimeoutUnknown(error);
        if (timeout !== null) return timeout;
        if (unknownOutcome(error)) return unknownFailure(error, ORG_COPY.orgAddressUnknown);
        return failed(error);
      }
    },
    async requestJoin(address: string, onStep: (step: JoinStep) => void) {
      let outcome: OrgJoinOutcome;
      try {
        outcome = await api.requestJoin(address);
      } catch (error) {
        const timeout = actorTimeoutUnknown(error);
        if (timeout !== null) return timeout;
        if (unknownOutcome(error)) return unknownFailure(error, ORG_COPY.requestUnknown);
        return failed(error);
      }
      for (const step of outcome.steps) onStep(step);
      await refresh(null);
      return { kind: 'ok', value: listedOrg(outcome.org) };
    },
    async setRequestPolicy(orgId, accept) {
      try {
        const value = await api.setRequestPolicy(orgId, accept);
        detailLoadGeneration.set(orgId, (detailLoadGeneration.get(orgId) ?? 0) + 1);
        confirmedPolicyByOrg.set(orgId, value.accept);
        store.update((state) => {
          const current = state.details[orgId];
          if (!current) return state;
          return {
            ...state,
            details: {
              ...state.details,
              [orgId]: { ...current, acceptRequests: value.accept },
            },
          };
        });
        return { kind: 'ok', value };
      } catch (error) {
        const timeout = actorTimeoutUnknown(error);
        if (timeout !== null) return timeout;
        if (unknownOutcome(error)) return unknownFailure(error, ORG_COPY.requestPolicyUnknown);
        return policyFailure(error);
      }
    },
  };
}

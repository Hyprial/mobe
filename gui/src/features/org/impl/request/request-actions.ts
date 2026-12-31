/**
 * Decision record (organisation request port, 2026-12-09):
 * - Surface actor timeouts as unknown outcomes.
 * - A successful policy write publishes the boolean returned by the daemon.
 */
import { DomainError } from '../../../../client';
import type { OrgNetworkResult } from '../../../../client/generated/types';
import type { OrgRequestApi, OrgJoinOutcome } from '../api/org-request-api';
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
  readonly reason?: string;
} {
  if (!(error instanceof DomainError) || !isRecord(error.data)) return {};
  const requestId =
    typeof error.data.requestId === 'string' && error.data.requestId.length > 0
      ? error.data.requestId
      : undefined;
  const retryAfterMs = positiveMs(error.data.retryAfterMs);
  const reason =
    typeof error.data.reason === 'string' && error.data.reason.length > 0
      ? error.data.reason
      : undefined;
  return {
    ...(requestId === undefined ? {} : { requestId }),
    ...(retryAfterMs === undefined ? {} : { retryAfterMs }),
    ...(reason === undefined ? {} : { reason }),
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

export function readRequestMailboxOpen(org: string, network: unknown): boolean | null {
  const openMap = isRecord(network) ? network.requestMailboxOpen : undefined;
  if (!isRecord(openMap) || !Object.prototype.hasOwnProperty.call(openMap, org)) return null;
  const open = openMap[org];
  return typeof open === 'boolean' ? open : null;
}

export function createOrgRequestActions(deps: {
  readonly api: OrgRequestApi;
  readonly canReadNetwork: (orgId: string) => boolean;
  readonly policyVersion: (orgId: string) => symbol | undefined;
  readonly commitPolicy: (orgId: string, accept: boolean) => void;
  readonly failed: (error: unknown) => OrgFailure;
  readonly unknownOutcome: (error: unknown) => boolean;
  readonly unknownFailure: (error: unknown, message: string) => OrgResult<never>;
  readonly requestOrg: (receipt: OrgSummary) => Promise<OrgSummary | null>;
}): Pick<Required<OrgGateway>, 'getOrgAddress' | 'requestJoin' | 'setRequestPolicy'> {
  const {
    api,
    commitPolicy,
    failed,
    unknownOutcome,
    unknownFailure,
    requestOrg,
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
      const version = deps.policyVersion(orgId);
      try {
        const value = await api.address(orgId);
        if (version === deps.policyVersion(orgId)) commitPolicy(orgId, true);
        return { kind: 'ok', value };
      } catch (error) {
        if (error instanceof DomainError && error.code === 'ORG_REQUESTS_CLOSED'
          && version === deps.policyVersion(orgId)) commitPolicy(orgId, false);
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
      const target = await requestOrg(outcome.org);
      return target ? { kind: 'ok', value: target } : { kind: 'skipped', message: ORG_COPY.requestUnconfirmed };
    },
    async setRequestPolicy(orgId, accept) {
      const version = deps.policyVersion(orgId);
      try {
        const value = await api.setRequestPolicy(orgId, accept);
        commitPolicy(orgId, value.accept);
        return { kind: 'ok', value };
      } catch (error) {
        const timeout = actorTimeoutUnknown(error);
        if (timeout !== null || unknownOutcome(error)) {
          const network = deps.canReadNetwork(orgId) ? await api.network(orgId).catch(() => null) : null;
          const observed = readAcceptRequests(orgId, network);
          if (observed !== null && version === deps.policyVersion(orgId)) {
            commitPolicy(orgId, observed);
            return unknownFailure(error, ORG_COPY.policyObserved(observed));
          }
          return timeout ?? unknownFailure(error, ORG_COPY.requestPolicyUnknown);
        }
        return policyFailure(error);
      }
    },
  };
}

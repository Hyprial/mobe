/**
 * Decision record (NIT-R1, 2026-12-09):
 * - Shared test fixtures and live-source harness for the split P2 mailbox test
 *   files (org-address / org-request / org-request-policy), keeping each test
 *   file well under 1000 lines and leaving dev04/ direct file count unchanged.
 */
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { DispatchState, RequestDiagnostics } from '../../../../src/client';
import { FixtureApp } from '../../../../src/dev/FixtureApp';
import { OrgDomainProvider } from '../../../../src/features/org/impl/domain/context';
import { createOrgLiveSource } from '../../../../src/features/org/impl/domain/live-source';
import { createOrgLiveSourceForPort, orgBackendFor } from '../../../support/org-backend';

export const SAMPLE_ADDRESS =
  'mobe-org:v1:eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIiLCJpc3N1ZXIiOiJodHRwczovL2lzc3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJhMWExYTFhMWExYTFhMWExYTFhMWExYTFhMWExYTFhMSIsIm9yZyI6Imdyb3VwLW1vYmUtZGV2In0';

export const SAMPLE_ADDRESS_RESULT = {
  org: 'group-mobe-dev',
  issuer: 'https://issuer.example.invalid',
  mailboxId: 'a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1',
  authorityServerPublic:
    'nodekey:1212121212121212121212121212121212121212121212121212121212121212',
  address: SAMPLE_ADDRESS,
};

export const SAMPLE_JOIN_RESULT = {
  org: 'group-mobe-dev',
  spaceId: 'space-mobe-dev',
  steps: [
    { kind: 'connect-inviter', ok: true, detail: 'connected' },
    { kind: 'join-org', ok: true, detail: 'joined' },
    { kind: 'register-device', ok: true, detail: 'registered' },
    { kind: 'connect-members', ok: true, detail: 'mapped' },
  ],
};

export const LIST_OWNER_AND_MEMBER = {
  orgs: [
    {
      org: 'group-mobe-dev',
      spaceId: 'space-mobe-dev',
      role: 'owner',
      devices: 2,
      state: 'active',
      authorityDevice: true,
    },
    {
      org: 'group-acme-lab',
      spaceId: 'space-acme-lab',
      role: 'member',
      devices: 1,
      state: 'active',
      authorityDevice: false,
    },
  ],
  leftOrgs: [],
};

export const LIST_TWO_OWNED_ORGS = {
  orgs: [
    {
      org: 'group-mobe-dev',
      spaceId: 'space-mobe-dev',
      role: 'owner',
      devices: 2,
      state: 'active',
      authorityDevice: true,
    },
    {
      org: 'group-acme-lab',
      spaceId: 'space-acme-lab',
      role: 'owner',
      devices: 1,
      state: 'active',
      authorityDevice: true,
    },
  ],
  leftOrgs: [],
};

export const LIST_EMPTY = { orgs: [], leftOrgs: [] };

export function networkResult(acceptRequests?: Record<string, boolean>) {
  return {
    orgs: ['group-mobe-dev'],
    unavailableOrgs: [],
    dataProblems: [],
    directory: { 'group-mobe-dev': [] },
    directoryPending: { 'group-mobe-dev': { contentPending: [] } },
    self: {
      deviceId: 'node-1',
      owner: 'alice',
      serverPublic: 'nodekey:1111111111111111111111111111111111111111111111111111111111111111',
      addressPresent: true,
      deviceUid: null,
    },
    mappedPeers: [],
    sidecar: null,
    paneStatus: {
      directory: { available: true },
      mappedPeers: { available: true },
      sidecar: { available: false },
    },
    sources: {
      directory: 'orgfs',
      mappedPeers: 'forwarding-sidecar',
      sidecar: 'forwarding-sidecar',
    },
    ...(acceptRequests === undefined ? {} : { acceptRequests }),
  };
}

export function diagnostics(dispatch: DispatchState, method: string): RequestDiagnostics {
  return {
    method,
    requestId: 'req-1',
    status: null,
    dispatch,
    catalogDigest: null,
    attempts: 1,
    startedAt: 0,
    durationMs: 1,
  };
}

export function fakePort(result: (method: string, params: Record<string, unknown>) => unknown) {
  const calls: { method: string; params: Record<string, unknown> }[] = [];
  return {
    calls,
    async request(method: string, params: Record<string, unknown>) {
      calls.push({ method, params });
      return result(method, params);
    },
  };
}

export function callsFor(port: ReturnType<typeof fakePort>, method: string) {
  return port.calls.filter((call) => call.method === method);
}

export function renderLive(
  port: ReturnType<typeof fakePort>,
  access?: (
    method: string,
  ) => { readonly available: true } | { readonly available: false; readonly code: string },
) {
  const source = access
    ? createOrgLiveSource(orgBackendFor(port), access)
    : createOrgLiveSourceForPort(port);
  const user = userEvent.setup();
  const view = render(
    <OrgDomainProvider source={source}>
      <FixtureApp dataMode="fixture" firstRunMode="complete" />
    </OrgDomainProvider>,
  );
  return { user, source, view };
}

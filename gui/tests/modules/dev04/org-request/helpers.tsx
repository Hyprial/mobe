/**
 * Decision record (NIT-R1, 2026-12-09):
 * - Shared test fixtures and live-source harness for the split P2 mailbox test
 *   files (org-address / org-request / org-request-policy), keeping each test
 *   file well under 1000 lines and leaving dev04/ direct file count unchanged.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { DispatchState, RequestDiagnostics } from '../../../../src/client';
import { createOrgLiveSource } from '../../../../src/features/org/impl/domain/live-source';
import { createOrgLiveSourceForPort, orgBackendFor } from '../../../support/org-backend';
import { harnessShell, mountOrgShell, orgPortDouble } from '../../../support/org/shell-harness';

export const SAMPLE_ORG_ID = '12345678-1234-4234-8234-123456789abc';
export const SAMPLE_ADDRESS =
  'mobe-org:v2:eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEiLCJpc3N1ZXIiOiJodHRwczovL2lzc3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJhYmNkZWZnaGlqa2xtbm9wcXJzdHV2Iiwib3JnSWQiOiIxMjM0NTY3OC0xMjM0LTQyMzQtODIzNC0xMjM0NTY3ODlhYmMifQ';

export const SAMPLE_ADDRESS_RESULT = {
  org: 'group-mobe-dev',
  issuer: 'https://issuer.example.invalid',
  mailboxId: 'abcdefghijklmnopqrstuv',
  authorityServerPublic: `nodekey:${'01'.repeat(32)}`,
  address: SAMPLE_ADDRESS,
};

export const SAMPLE_JOIN_RESULT = {
  org: 'group-mobe-dev',
  spaceId: SAMPLE_ORG_ID,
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
        name: 'mobe-dev',
        spaceId: SAMPLE_ORG_ID,
      role: 'owner',
      devices: 2,
      state: 'active',
      authorityDevice: true,
    },
    {
      org: 'group-acme-lab',
        name: 'acme-lab',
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
        name: 'mobe-dev',
        spaceId: SAMPLE_ORG_ID,
      role: 'owner',
      devices: 2,
      state: 'active',
      authorityDevice: true,
    },
    {
      org: 'group-acme-lab',
        name: 'acme-lab',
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

export function networkResult(
  acceptRequests?: Record<string, boolean>,
  requestMailboxOpen?: Record<string, boolean>,
) {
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
    ...(requestMailboxOpen === undefined ? {} : { requestMailboxOpen }),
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

export const fakePort = orgPortDouble;

export function callsFor(port: ReturnType<typeof fakePort>, method: string) {
  return port.calls.filter((call) => call.method === method);
}

export async function renderLive(
  port: ReturnType<typeof fakePort>,
  access?: (
    method: string,
  ) => { readonly available: true } | { readonly available: false; readonly code: string },
) {
  const source = access
    ? createOrgLiveSource(orgBackendFor(port), access)
    : createOrgLiveSourceForPort(port);
  const user = userEvent.setup();
  const view = await act(async () => mountOrgShell(port, { capabilities: { orgSource: source } }));
  return { user, source, view };
}

export function openManage(orgId = 'group-mobe-dev') {
  act(() => harnessShell().navigate({ page: 'org-manage', orgId }));
}

export async function openRequest() {
  act(() => harnessShell().navigate({ page: 'org' }));
  fireEvent.click(await screen.findByRole('button', { name: '申请加入组织' }));
}

export async function openRequestWithTimers() {
  await act(async () => harnessShell().openPopover('org-dialog'));
  await act(async () => fireEvent.click(screen.getByRole('tab', { name: '申请加入' })));
}

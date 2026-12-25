/**
 * Decision record (dev-org-request & NIT-R1, 2026-12-09):
 * - Covers P2 mailbox API contract shape validation and org.address display,
 *   clipboard copy, non-leakage, org-switch/unmount clearing, and error mapping.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { DomainError, TransportError } from '../../../../src/client';
import { ORG_COPY } from '../../../../src/features/org/impl/domain/copy';
import { validateOrgAddress } from '../../../../src/features/org/impl/domain/validation';
import {
  ORG_RESULT_INVALID,
  OrgResultShapeError,
} from '../../../../src/features/org/impl/api/org-request-api';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
} from '../../../support/org-backend';
import { stubRadixPointerApis } from '../org-render';
import {
  LIST_OWNER_AND_MEMBER,
  LIST_TWO_OWNED_ORGS,
  SAMPLE_ADDRESS,
  SAMPLE_ADDRESS_RESULT,
  SAMPLE_JOIN_RESULT,
  SAMPLE_ORG_ID,
  callsFor,
  diagnostics,
  fakePort,
  networkResult,
  renderLive,
  openManage,
} from './helpers';

beforeAll(stubRadixPointerApis);

const V2_ORG_ID = SAMPLE_ORG_ID;
const V2_ADDRESS = SAMPLE_ADDRESS;
const V2_ADDRESS_RESULT = SAMPLE_ADDRESS_RESULT;
const V2_PAYLOAD = {
  authorityServerPublic: V2_ADDRESS_RESULT.authorityServerPublic,
  issuer: V2_ADDRESS_RESULT.issuer,
  mailboxId: V2_ADDRESS_RESULT.mailboxId,
  orgId: V2_ORG_ID,
};
const V2_PAYLOAD_WITHOUT_ORG_ID = {
  authorityServerPublic: V2_PAYLOAD.authorityServerPublic,
  issuer: V2_PAYLOAD.issuer,
  mailboxId: V2_PAYLOAD.mailboxId,
};

function addressWithPayload(payload: string): string {
  return `mobe-org:v2:${Buffer.from(payload, 'utf8').toString('base64url')}`;
}

function addressWithRecord(record: unknown): string {
  return addressWithPayload(JSON.stringify(record));
}

describe('org request mailbox: API validation', () => {
  it('accepts the exact shared v2 address and keeps identity across a display rename', async () => {
    const port = fakePort((method) => {
      if (method === 'org.address') return V2_ADDRESS_RESULT;
      if (method === 'org.request') {
        return { ...SAMPLE_JOIN_RESULT, org: 'group-renamed', spaceId: V2_ORG_ID };
      }
      return {};
    });
    const api = createOrgRequestApiForPort(port);

    expect(Buffer.from(V2_ADDRESS.slice('mobe-org:v2:'.length), 'base64url').toString('utf8')).toBe(
      JSON.stringify(V2_PAYLOAD),
    );
    expect(await api.address('group-mobe-dev')).toEqual(V2_ADDRESS_RESULT);
    await expect(api.requestJoin(V2_ADDRESS)).resolves.toMatchObject({
      org: { id: 'group-renamed', name: '名称同步中' },
      steps: ['connect', 'join', 'register', 'peers'],
    });
    expect(port.calls).toEqual([
      { method: 'org.address', params: { org: 'group-mobe-dev' } },
      { method: 'org.request', params: { address: V2_ADDRESS } },
    ]);
  });

  it('accepts a non-ASCII issuer only in Python-canonical escaped JSON', async () => {
    const issuer = 'https://issuer.example.invalid/组织';
    const address = addressWithPayload(
      JSON.stringify({ ...V2_PAYLOAD, issuer }).replaceAll('组织', '\\u7ec4\\u7ec7'),
    );
    const api = createOrgRequestApiForPort(
      fakePort(() => ({ ...V2_ADDRESS_RESULT, issuer, address })),
    );
    await expect(api.address('group-mobe-dev')).resolves.toMatchObject({ issuer, address });
  });

  it('rejects a non-ASCII issuer written as literal JSON', async () => {
    const issuer = 'https://issuer.example.invalid/组织';
    const address = addressWithRecord({ ...V2_PAYLOAD, issuer });
    const api = createOrgRequestApiForPort(
      fakePort(() => ({ ...V2_ADDRESS_RESULT, issuer, address })),
    );
    await expect(api.address('group-mobe-dev')).rejects.toMatchObject({
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });

  it.each([
    'https:issuer.example.invalid',
    'https:\\\\issuer.example.invalid',
  ])('rejects malformed HTTPS authority syntax %s', async (issuer) => {
    const address = addressWithRecord({ ...V2_PAYLOAD, issuer });
    const api = createOrgRequestApiForPort(
      fakePort(() => ({ ...V2_ADDRESS_RESULT, issuer, address })),
    );
    await expect(api.address('group-mobe-dev')).rejects.toMatchObject({
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });

  it.each([
    { name: 'v1 version', address: V2_ADDRESS.replace('mobe-org:v2:', 'mobe-org:v1:') },
    { name: 'padded base64url', address: `${V2_ADDRESS}=` },
    { name: 'noncanonical base64url trailing bits', address: `${V2_ADDRESS.slice(0, -1)}R` },
    {
      name: 'noncanonical field order',
      address: addressWithRecord({
        orgId: V2_PAYLOAD.orgId,
        mailboxId: V2_PAYLOAD.mailboxId,
        issuer: V2_PAYLOAD.issuer,
        authorityServerPublic: V2_PAYLOAD.authorityServerPublic,
      }),
    },
    { name: 'noncanonical JSON whitespace', address: addressWithPayload(` ${JSON.stringify(V2_PAYLOAD)}`) },
    {
      name: 'duplicate JSON field',
      address: addressWithPayload(`${JSON.stringify(V2_PAYLOAD).slice(0, -1)},"orgId":"${V2_ORG_ID}"}`),
    },
    { name: 'mutable display-name field', address: addressWithRecord({ ...V2_PAYLOAD, org: 'group-mobe-dev' }) },
    { name: 'missing orgId', address: addressWithRecord(V2_PAYLOAD_WITHOUT_ORG_ID) },
    { name: 'non-string orgId', address: addressWithRecord({ ...V2_PAYLOAD, orgId: null }) },
    { name: 'uppercase UUID', address: addressWithRecord({ ...V2_PAYLOAD, orgId: V2_ORG_ID.toUpperCase() }) },
    {
      name: 'non-v4 UUID',
      address: addressWithRecord({ ...V2_PAYLOAD, orgId: '12345678-1234-3234-8234-123456789abc' }),
    },
    {
      name: 'non-RFC-variant UUID',
      address: addressWithRecord({ ...V2_PAYLOAD, orgId: '12345678-1234-4234-7234-123456789abc' }),
    },
    {
      name: 'nonnormalized issuer',
      address: addressWithRecord({ ...V2_PAYLOAD, issuer: `${V2_PAYLOAD.issuer}/` }),
    },
    {
      name: 'non-HTTPS issuer',
      address: addressWithRecord({ ...V2_PAYLOAD, issuer: 'http://issuer.example.invalid' }),
    },
    { name: 'invalid mailbox', address: addressWithRecord({ ...V2_PAYLOAD, mailboxId: 'bad/mailbox' }) },
    {
      name: 'zero authority key',
      address: addressWithRecord({ ...V2_PAYLOAD, authorityServerPublic: `nodekey:${'00'.repeat(32)}` }),
    },
  ])('rejects $name as unknown', async ({ address }) => {
    const api = createOrgRequestApiForPort(
      fakePort(() => ({ ...V2_ADDRESS_RESULT, address })),
    );
    await expect(api.address('group-mobe-dev')).rejects.toMatchObject({
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });

  it.each([
    { field: 'issuer', value: 'https://other.example.invalid' },
    { field: 'mailboxId', value: 'other-mailbox' },
    { field: 'authorityServerPublic', value: `nodekey:${'02'.repeat(32)}` },
  ] as const)('rejects an outer $field that differs from the encoded address fields', async ({ field, value }) => {
    const api = createOrgRequestApiForPort(
      fakePort(() => ({ ...V2_ADDRESS_RESULT, [field]: value })),
    );
    await expect(api.address('group-mobe-dev')).rejects.toMatchObject({
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });

  it.each([
    { name: 'wrong directory UUID', receipt: { ...SAMPLE_JOIN_RESULT, spaceId: '12345678-1234-4234-8234-123456789abd' } },
    { name: 'incomplete receipt', receipt: { ...SAMPLE_JOIN_RESULT, steps: SAMPLE_JOIN_RESULT.steps.slice(0, 3) } },
  ])('treats $name as unknown', async ({ receipt }) => {
    const api = createOrgRequestApiForPort(fakePort(() => receipt));
    await expect(api.requestJoin(SAMPLE_ADDRESS)).rejects.toMatchObject({
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });

  it.each([
    V2_ADDRESS.replace('mobe-org:v2:', 'mobe-org:v1:'),
    `${V2_ADDRESS}=`,
    addressWithRecord({ ...V2_PAYLOAD, issuer: 'https:issuer.example.invalid' }),
  ])('rejects a noncanonical request token before invoking org.request', async (address) => {
    const port = fakePort(() => SAMPLE_JOIN_RESULT);
    const api = createOrgRequestApiForPort(port);
    await expect(api.requestJoin(address)).rejects.toMatchObject({
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
    expect(port.calls).toEqual([]);
  });

  it('validates org.address, org.request, and org.request_policy.set shapes and rejects malformed results as unknown', async () => {
    const port = fakePort((method) => {
      if (method === 'org.address') return SAMPLE_ADDRESS_RESULT;
      if (method === 'org.request') return SAMPLE_JOIN_RESULT;
      if (method === 'org.request_policy.set') return { org: 'group-mobe-dev', accept: false };
      return {};
    });
    const api = createOrgRequestApiForPort(port) as unknown as {
      address(org: string): Promise<typeof SAMPLE_ADDRESS_RESULT>;
      requestJoin(address: string): Promise<{ org: { id: string }; steps: readonly string[] }>;
      setRequestPolicy(org: string, accept: boolean): Promise<{ org: string; accept: boolean }>;
    };

    expect(await api.address('group-mobe-dev')).toEqual(SAMPLE_ADDRESS_RESULT);
    expect(await api.requestJoin(SAMPLE_ADDRESS)).toMatchObject({
      org: { id: 'group-mobe-dev' },
      steps: ['connect', 'join', 'register', 'peers'],
    });
    expect(await api.setRequestPolicy('group-mobe-dev', false)).toEqual({
      org: 'group-mobe-dev',
      accept: false,
    });
    expect(port.calls).toEqual([
      { method: 'org.address', params: { org: 'group-mobe-dev' } },
      { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
      { method: 'org.request_policy.set', params: { org: 'group-mobe-dev', accept: false } },
    ]);

    const badAddressApi = createOrgRequestApiForPort(
      fakePort(() => ({ ...SAMPLE_ADDRESS_RESULT, address: 'not-a-valid-address' })),
    ) as unknown as { address(org: string): Promise<unknown> };
    await expect(badAddressApi.address('group-mobe-dev')).rejects.toMatchObject({
      name: OrgResultShapeError.name,
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });

    const badPolicyApi = createOrgRequestApiForPort(
      fakePort(() => ({ org: 'group-mobe-dev', accept: 'yes' })),
    ) as unknown as { setRequestPolicy(org: string, accept: boolean): Promise<unknown> };
    await expect(badPolicyApi.setRequestPolicy('group-mobe-dev', true)).rejects.toMatchObject({
      name: OrgResultShapeError.name,
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });
});

describe('org request mailbox: operator address input', () => {
  it.each([
    V2_ADDRESS,
    ` \n${V2_ADDRESS}\t `,
    `"${V2_ADDRESS}"`,
    `'${V2_ADDRESS}'`,
  ])('accepts a canonical v2 address with operator decoration: %s', (raw) => {
    expect(validateOrgAddress(raw)).toBeNull();
  });

  it.each([
    { raw: '', error: '请粘贴组织地址' },
    { raw: '   ', error: '请粘贴组织地址' },
    { raw: V2_ADDRESS.replace('mobe-org:v2:', 'mobe-org:v1:'), error: '请粘贴有效的 mobe-org:v2: 组织地址' },
    { raw: `${V2_ADDRESS}=`, error: '请粘贴有效的 mobe-org:v2: 组织地址' },
    { raw: `"${V2_ADDRESS}'`, error: '请粘贴有效的 mobe-org:v2: 组织地址' },
  ])('rejects invalid operator input with a field error', ({ raw, error }) => {
    expect(validateOrgAddress(raw)).toBe(error);
  });
});

describe('org request mailbox: org address display and copy', () => {
  it('shows org address for owner, copies without leaking to log/URL/storage, and clears on org switch or unmount', async () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {});
    const infoSpy = vi.spyOn(console, 'info').mockImplementation(() => {});
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const port = fakePort((method, params) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.address') return { ...SAMPLE_ADDRESS_RESULT, org: String(params.org) };
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      return {};
    });
    const href = window.location.href;
    const { user } = await renderLive(port);
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
    try {
      openManage();

      expect(
        screen.getByText(/多人可以使用同一个组织地址/),
      ).toHaveTextContent('「申请加入」');
      expect(screen.getByText(/非成员持有组织地址/)).toHaveTextContent('通过核验后自动加入');
      expect(screen.getByText(/非成员持有组织地址/)).toHaveTextContent('关闭后仅拒绝非成员的新申请');
      await user.click(screen.getByRole('button', { name: '显示组织地址' }));

      expect(callsFor(port, 'org.address')).toEqual([
        { method: 'org.address', params: { org: 'group-mobe-dev' } },
      ]);
      const addrEl = await screen.findByText(SAMPLE_ADDRESS);
      const resultBox = addrEl.closest('[data-org-address-result]') as HTMLElement;
      expect(resultBox).toBeTruthy();

      await user.click(within(resultBox).getByRole('button', { name: '复制组织地址' }));
      expect(writeText).toHaveBeenCalledWith(SAMPLE_ADDRESS);
      expect(await within(resultBox).findByText(/已复制/)).toBeInTheDocument();

      expect(window.location.href).toBe(href);
      expect(window.localStorage.length).toBe(0);
      expect(window.sessionStorage.length).toBe(0);
      const toastText = document.querySelector('.toast-host')?.textContent ?? '';
      expect(toastText).not.toContain(SAMPLE_ADDRESS);
      for (const spy of [logSpy, infoSpy, warnSpy, errorSpy]) {
        expect(spy.mock.calls.flat().map(String).join(' ')).not.toContain(SAMPLE_ADDRESS);
      }

      openManage('group-acme-lab');
      expect(await screen.findByRole('heading', { name: '管理组织 · acme-lab' })).toBeInTheDocument();
      expect(screen.queryByText(SAMPLE_ADDRESS)).toBeNull();

      await user.click(screen.getByRole('button', { name: '显示组织地址' }));
      expect(await screen.findByText(SAMPLE_ADDRESS)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('tab', { name: '子组织' }));
      expect(screen.queryByRole('button', { name: '显示组织地址' })).toBeNull();
      fireEvent.click(screen.getByRole('tab', { name: '基础信息' }));
      expect(screen.getByRole('button', { name: '显示组织地址' })).toBeInTheDocument();
      expect(screen.queryByText(SAMPLE_ADDRESS)).toBeNull();
    } finally {
      logSpy.mockRestore();
      infoSpy.mockRestore();
      warnSpy.mockRestore();
      errorSpy.mockRestore();
      writeText.mockRestore();
    }
  });

  it('hides org address control for non-owner member and separates failure vs unknown outcome', async () => {
    const memberPort = fakePort((method) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      return {};
    });
    const first = await renderLive(memberPort);
    openManage();
    openManage('group-acme-lab');
    expect(screen.queryByRole('button', { name: '显示组织地址' })).toBeNull();
    first.view.unmount();

    const failPort = fakePort((method) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.address') {
        throw new DomainError(
          'ORG_REQUESTS_CLOSED',
          'membership requests are closed',
          null,
          diagnostics('dispatched', 'org.address'),
        );
      }
      return {};
    });
    const second = await renderLive(failPort);
    openManage();
    await second.user.click(screen.getByRole('button', { name: '显示组织地址' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/已关闭加入申请/);
    expect(screen.queryByText(SAMPLE_ADDRESS)).toBeNull();
    second.view.unmount();

    const unknownPort = fakePort((method) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.address') {
        throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.address'));
      }
      return {};
    });
    const third = await renderLive(unknownPort);
    openManage();
    await third.user.click(screen.getByRole('button', { name: '显示组织地址' }));
    const status = await screen.findByText(/结果未知/);
    expect(status.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(SAMPLE_ADDRESS)).toBeNull();
    third.view.unmount();

    let resolveAddress!: (value: unknown) => void;
    const delayedPort = fakePort((method) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.address') {
        return new Promise((resolve) => {
          resolveAddress = resolve;
        });
      }
      return {};
    });
    const fourth = await renderLive(delayedPort);
    openManage();
    await fourth.user.click(screen.getByRole('button', { name: '显示组织地址' }));
    openManage('group-acme-lab');
    expect(await screen.findByRole('heading', { name: '管理组织 · acme-lab' })).toBeInTheDocument();
    resolveAddress(SAMPLE_ADDRESS_RESULT);
    await waitFor(() => expect(callsFor(delayedPort, 'org.address')).toHaveLength(1));
    expect(screen.queryByText(SAMPLE_ADDRESS)).toBeNull();
  });

  it('shows clipboard copy error and maps all org.address contract error codes to Chinese', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.address') return SAMPLE_ADDRESS_RESULT;
      return {};
    });
    const { user, view } = await renderLive(port);
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
    try {
      openManage();
      await user.click(screen.getByRole('button', { name: '显示组织地址' }));
      const box = (await screen.findByText(SAMPLE_ADDRESS)).closest('[data-org-address-result]') as HTMLElement;
      await user.click(within(box).getByRole('button', { name: '复制组织地址' }));
      expect(await screen.findByRole('alert')).toHaveTextContent(ORG_COPY.copyFailed);
    } finally {
      writeText.mockRestore();
      view.unmount();
    }

    const addressCodes = [
      'INVALID_ARGUMENT',
      'unknown-space',
      'ORG_ACTION_NOT_AUTHORIZED',
      'AUTHORITY_UNREACHABLE',
      'IDENTITY_CONFLICT',
      'IDENTITY_UNBOUND',
      'SERVICE_UNAVAILABLE',
      'ORG_REQUESTS_CLOSED',
    ] as const;
    for (const code of addressCodes) {
      const errPort = fakePort(() => {
        throw new DomainError(code, `raw-${code}`, null, diagnostics('dispatched', 'org.address'));
      });
      const source = createOrgLiveSourceForPort(errPort);
      let snap = source.initial;
      const gw = source.createGateway({ get: () => snap, update: (fn) => { snap = fn(snap); } });
      const res = await gw.getOrgAddress!('group-mobe-dev');
      expect(res, code).toMatchObject({ kind: 'failed', code });
      if (res.kind === 'failed') expect(res.message, code).not.toBe(`raw-${code}`);
    }
  });
});

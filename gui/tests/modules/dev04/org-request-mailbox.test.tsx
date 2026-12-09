/**
 * Decision record (dev-org-request, 2026-12-09):
 * - Covers P2 mailbox-mediated organization admission and policy flows on the
 *   legacy org workspace: org.address display/copy/clear, org.request join with
 *   REQUEST_PENDING explicit resume, RATE_LIMITED cooldown, full contract error
 *   code Chinese mapping, and org.request_policy.set switch backed by
 *   org.network acceptRequests[org] (missing key = unknown).
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  DomainError,
  TransportError,
  type DispatchState,
  type RequestDiagnostics,
} from '../../../src/client';
import { FixtureApp } from '../../../src/dev/FixtureApp';
import { ORG_COPY } from '../../../src/features/org/impl/domain/copy';
import { OrgDomainProvider } from '../../../src/features/org/impl/domain/context';
import { createOrgLiveSource } from '../../../src/features/org/impl/domain/live-source';
import { orgMethodRefusal } from '../../../src/features/org/impl/api/method-access';
import { useCountdown } from '../../../src/features/org/impl/request/OrgRequestPanels';
import {
  ORG_RESULT_INVALID,
  OrgResultShapeError,
} from '../../../src/features/org/impl/api/org-request-api';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
  orgBackendFor,
} from '../../support/org-backend';
import { expectUnavailableToast } from '../../support/notify-harness';
import { openOrgTab, openRail, stubRadixPointerApis } from './org-render';

beforeAll(stubRadixPointerApis);

const SAMPLE_ADDRESS =
  'mobe-org:v1:eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIxMjEyMTIiLCJpc3N1ZXIiOiJodHRwczovL2lzc3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJhMWExYTFhMWExYTFhMWExYTFhMWExYTFhMWExYTFhMSIsIm9yZyI6Imdyb3VwLW1vYmUtZGV2In0';

const SAMPLE_ADDRESS_RESULT = {
  org: 'group-mobe-dev',
  issuer: 'https://issuer.example.invalid',
  mailboxId: 'a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1',
  authorityServerPublic:
    'nodekey:1212121212121212121212121212121212121212121212121212121212121212',
  address: SAMPLE_ADDRESS,
};

const SAMPLE_JOIN_RESULT = {
  org: 'group-mobe-dev',
  spaceId: 'space-mobe-dev',
  steps: [
    { kind: 'connect-inviter', ok: true, detail: 'connected' },
    { kind: 'join-org', ok: true, detail: 'joined' },
    { kind: 'register-device', ok: true, detail: 'registered' },
    { kind: 'connect-members', ok: true, detail: 'mapped' },
  ],
};

const LIST_OWNER_AND_MEMBER = {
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

const LIST_TWO_OWNED_ORGS = {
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

const LIST_EMPTY = { orgs: [], leftOrgs: [] };

function networkResult(acceptRequests?: Record<string, boolean>) {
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

function diagnostics(dispatch: DispatchState, method: string): RequestDiagnostics {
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

function fakePort(result: (method: string, params: Record<string, unknown>) => unknown) {
  const calls: { method: string; params: Record<string, unknown> }[] = [];
  return {
    calls,
    async request(method: string, params: Record<string, unknown>) {
      calls.push({ method, params });
      return result(method, params);
    },
  };
}

function callsFor(port: ReturnType<typeof fakePort>, method: string) {
  return port.calls.filter((call) => call.method === method);
}

function renderLive(
  port: ReturnType<typeof fakePort>,
  access?: (method: string) => { readonly available: true } | { readonly available: false; readonly code: string },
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

describe('org request mailbox: API validation', () => {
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
    const { user } = renderLive(port);
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
    try {
      await openRail(user, '组织');
      expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
      await openOrgTab(user, '邀请');

      expect(
        screen.getByText(/对方用这个地址申请加入；是否自动通过取决于.*接受申请.*开关/),
      ).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: '显示组织地址' }));

      expect(callsFor(port, 'org.address')).toEqual([
        { method: 'org.address', params: { org: 'group-mobe-dev' } },
      ]);
      const addrEl = await screen.findByText(SAMPLE_ADDRESS);
      const resultBox = addrEl.closest('[data-org-address-result]') as HTMLElement;
      expect(resultBox).toBeTruthy();

      await user.click(within(resultBox).getByRole('button', { name: '复制' }));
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

      await user.click(screen.getByLabelText('查看组织'));
      await user.click(screen.getByRole('option', { name: 'acme-lab' }));
      expect(screen.getByRole('heading', { name: 'acme-lab' })).toBeInTheDocument();
      expect(screen.queryByText(SAMPLE_ADDRESS)).toBeNull();

      await user.click(screen.getByRole('button', { name: '显示组织地址' }));
      expect(await screen.findByText(SAMPLE_ADDRESS)).toBeInTheDocument();
      await openOrgTab(user, '概览');
      await openOrgTab(user, '邀请');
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
    const first = renderLive(memberPort);
    await openRail(first.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await first.user.click(screen.getByLabelText('查看组织'));
    await first.user.click(screen.getByRole('option', { name: 'acme-lab' }));
    await openOrgTab(first.user, '邀请');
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
    const second = renderLive(failPort);
    await openRail(second.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(second.user, '邀请');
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
    const third = renderLive(unknownPort);
    await openRail(third.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(third.user, '邀请');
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
    const fourth = renderLive(delayedPort);
    await openRail(fourth.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(fourth.user, '邀请');
    await fourth.user.click(screen.getByRole('button', { name: '显示组织地址' }));
    await fourth.user.click(screen.getByLabelText('查看组织'));
    await fourth.user.click(screen.getByRole('option', { name: 'acme-lab' }));
    expect(screen.getByRole('heading', { name: 'acme-lab' })).toBeInTheDocument();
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
    const { user, view } = renderLive(port);
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('denied'));
    try {
      await openRail(user, '组织');
      expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
      await openOrgTab(user, '邀请');
      await user.click(screen.getByRole('button', { name: '显示组织地址' }));
      const box = (await screen.findByText(SAMPLE_ADDRESS)).closest('[data-org-address-result]') as HTMLElement;
      await user.click(within(box).getByRole('button', { name: '复制' }));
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

describe('org request mailbox: request join flow', () => {
  it('completes org.request join with the same stepper and joined result as invite join', async () => {
    let joined = false;
    const port = fakePort((method) => {
      if (method === 'org.list') {
        return joined ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
      }
      if (method === 'org.request') {
        joined = true;
        return SAMPLE_JOIN_RESULT;
      }
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      return {};
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByText(ORG_COPY.noOrgsTitle)).toBeInTheDocument();
    await openOrgTab(user, '邀请');
    await user.click(screen.getByRole('tab', { name: '申请加入' }));

    const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
    await user.type(input, SAMPLE_ADDRESS);
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    expect(callsFor(port, 'org.request')).toEqual([
      { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
    ]);
    expect(await screen.findByText('已加入 mobe-dev')).toBeInTheDocument();
    expect(screen.getByLabelText('加入进度')).toBeInTheDocument();
    expect(screen.getByText('连接成员')).toBeInTheDocument();
    expect(input).toHaveValue('');
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('handles REQUEST_PENDING with disabled resume button until retryAfterMs and resumes with the same address', async () => {
    vi.useFakeTimers();
    try {
      let attempts = 0;
      const port = fakePort((method) => {
        if (method === 'org.list') {
          return attempts >= 2 ? LIST_OWNER_AND_MEMBER : LIST_EMPTY;
        }
        if (method === 'org.request') {
          attempts += 1;
          if (attempts === 1) {
            throw new DomainError(
              'REQUEST_PENDING',
              'awaiting authority reply',
              { requestId: 'request-example', retryAfterMs: 5000 },
              diagnostics('dispatched', 'org.request'),
            );
          }
          return SAMPLE_JOIN_RESULT;
        }
        if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
        return {};
      });

      const source = createOrgLiveSourceForPort(port);
      render(
        <OrgDomainProvider source={source}>
          <FixtureApp dataMode="fixture" firstRunMode="complete" />
        </OrgDomainProvider>,
      );

      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '组织' }));
      });
      await act(async () => {
        await Promise.resolve();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '邀请' }));
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '申请加入' }));
      });

      const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
      await act(async () => {
        fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
        await Promise.resolve();
      });

      expect(screen.getByText('申请已提交，组织暂时不在线')).toBeInTheDocument();
      const resumeBtn = screen.getByRole('button', { name: '再次查询' });
      expect(resumeBtn).toBeDisabled();
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        vi.advanceTimersByTime(3000);
      });
      expect(resumeBtn).toBeDisabled();
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        vi.advanceTimersByTime(2500);
      });
      expect(resumeBtn).toBeEnabled();
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        fireEvent.click(resumeBtn);
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(callsFor(port, 'org.request')).toEqual([
        { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
        { method: 'org.request', params: { address: SAMPLE_ADDRESS } },
      ]);
      expect(screen.getByText('已加入 mobe-dev')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('disables submit during RATE_LIMITED retryAfterMs cooldown and re-enables afterwards', async () => {
    vi.useFakeTimers();
    try {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(
            'RATE_LIMITED',
            'too many requests',
            { retryAfterMs: 4000 },
            diagnostics('dispatched', 'org.request'),
          );
        }
        return {};
      });
      const source = createOrgLiveSourceForPort(port);
      render(
        <OrgDomainProvider source={source}>
          <FixtureApp dataMode="fixture" firstRunMode="complete" />
        </OrgDomainProvider>,
      );

      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '组织' }));
      });
      await act(async () => {
        await Promise.resolve();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '邀请' }));
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '申请加入' }));
      });
      await act(async () => {
        fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
          target: { value: SAMPLE_ADDRESS },
        });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
        await Promise.resolve();
      });

      const alert = screen.getByRole('alert');
      expect(alert).toHaveTextContent(/过于频繁/);
      const submitBtn = screen.getByRole('button', { name: '申请加入' });
      expect(submitBtn).toBeDisabled();

      await act(async () => {
        vi.advanceTimersByTime(4500);
      });
      expect(submitBtn).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('maps contract org.request rejection codes to Chinese messages without meaningless retry button', async () => {
    const cases: readonly [string, RegExp][] = [
      ['ORG_REQUESTS_CLOSED', /已关闭加入申请/],
      ['REQUEST_EXPIRED', /已过期/],
      ['MEMBER_CONFLICT', /已是该组织成员/],
      ['INVALID_ARGUMENT', /地址无效|格式错误/],
      ['invalid-argument', /地址无效|格式错误/],
      ['MEMBERSHIP_NOT_INITIALIZED', /组织网络尚未就绪/],
      ['MEMBERSHIP_SIDECAR_TIMEOUT', /响应超时/],
      ['DEVICE_RECORD_MISSING', /设备密钥/],
      ['FORWARDING_UNAVAILABLE', /转发尚未就绪/],
      ['no-holder-online', /在线节点/],
      ['not-a-member', /成员同步/],
      ['unknown-space', /组织空间/],
      ['unavailable', /离线/],
      ['IDENTITY_CONFLICT', /身份.*不匹配|不一致/],
      ['IDENTITY_UNBOUND', /未绑定/],
      ['AUTHORITY_PIN_MISMATCH', /权威身份|不一致/],
      ['ORG_REQUEST_AUTHORITY_CHANGED', /权威设备已变更|最新/],
      ['AUTHORITY_UNREACHABLE', /权威设备|连接/],
      ['SERVICE_UNAVAILABLE', /离线|稍后再试/],
      ['MEMBER_REVOKED', /已.*撤销/],
      ['MEMBER_UNKNOWN', /上级组织/],
      ['ORG_ACTION_NOT_AUTHORIZED', /权限/],
    ];

    for (const [code, expected] of cases) {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(code, `raw-${code}`, null, diagnostics('dispatched', 'org.request'));
        }
        return {};
      });
      const { user, view } = renderLive(port);
      await openRail(user, '组织');
      expect(await screen.findByText(ORG_COPY.noOrgsTitle)).toBeInTheDocument();
      await openOrgTab(user, '邀请');
      await user.click(screen.getByRole('tab', { name: '申请加入' }));
      fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
        target: { value: SAMPLE_ADDRESS },
      });
      await user.click(screen.getByRole('button', { name: '申请加入' }));

      const alert = await screen.findByRole('alert');
      expect(alert, code).toHaveTextContent(expected);
      expect(alert, code).not.toHaveTextContent(`raw-${code}`);
      expect(within(alert).queryByRole('button', { name: '重试' }), code).toBeNull();
      expect(screen.queryByText(/^已加入/), code).toBeNull();
      view.unmount();
    }
  });

  it('renders unknown warning without auto-retry on org.request transport timeout', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_EMPTY;
      if (method === 'org.request') {
        throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.request'));
      }
      return {};
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByText(ORG_COPY.noOrgsTitle)).toBeInTheDocument();
    await openOrgTab(user, '邀请');
    await user.click(screen.getByRole('tab', { name: '申请加入' }));
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
      target: { value: SAMPLE_ADDRESS },
    });
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    const status = await screen.findByText(ORG_COPY.requestUnknown);
    expect(status.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/^已加入/)).toBeNull();
    expect(callsFor(port, 'org.request')).toHaveLength(1);
  });

  it('MAJOR-1 & MINOR-1: disables primary submit and blocks Enter during REQUEST_PENDING wait without zero-frame flash', async () => {
    vi.useFakeTimers();
    try {
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          throw new DomainError(
            'REQUEST_PENDING',
            'awaiting authority reply',
            { requestId: 'req-lock', retryAfterMs: 5000 },
            diagnostics('dispatched', 'org.request'),
          );
        }
        return {};
      });
      const source = createOrgLiveSourceForPort(port);
      render(
        <OrgDomainProvider source={source}>
          <FixtureApp dataMode="fixture" firstRunMode="complete" />
        </OrgDomainProvider>,
      );

      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '组织' }));
      });
      await act(async () => {
        await Promise.resolve();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '邀请' }));
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '申请加入' }));
      });

      const input = screen.getByLabelText(/^组织地址/, { selector: 'input' });
      const submitBtn = screen.getByRole('button', { name: '申请加入' });
      await act(async () => {
        fireEvent.change(input, { target: { value: SAMPLE_ADDRESS } });
      });
      await act(async () => {
        fireEvent.click(submitBtn);
        await Promise.resolve();
      });

      expect(screen.getByText('申请已提交，组织暂时不在线')).toBeInTheDocument();
      expect(submitBtn).toBeDisabled();
      expect(screen.getByRole('button', { name: '再次查询' })).toBeDisabled();

      await act(async () => {
        fireEvent.submit(input.closest('form') as HTMLFormElement);
        await Promise.resolve();
      });
      expect(callsFor(port, 'org.request')).toHaveLength(1);

      await act(async () => {
        fireEvent.change(input, { target: { value: `${SAMPLE_ADDRESS}X` } });
      });
      expect(submitBtn).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('MAJOR-2: renders ORG_ACTOR_TIMEOUT from org.request as unknown warning status instead of failure alert', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_EMPTY;
      if (method === 'org.request') {
        throw new DomainError(
          'ORG_ACTOR_TIMEOUT',
          'The organization actor did not finish within the wait budget.',
          null,
          diagnostics('dispatched', 'org.request'),
        );
      }
      return {};
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByText(ORG_COPY.noOrgsTitle)).toBeInTheDocument();
    await openOrgTab(user, '邀请');
    await user.click(screen.getByRole('tab', { name: '申请加入' }));
    fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
      target: { value: SAMPLE_ADDRESS },
    });
    await user.click(screen.getByRole('button', { name: '申请加入' }));

    const status = await screen.findByText(/超时.*结果未知/);
    expect(status.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/申请未完成/)).toBeNull();
    expect(screen.queryByText(/^已加入/)).toBeNull();
  });

  it('MINOR-2: cleans up countdown timers and ignores in-flight org.request response on unmount', async () => {
    vi.useFakeTimers();
    try {
      let resolveReq!: (value: unknown) => void;
      const port = fakePort((method) => {
        if (method === 'org.list') return LIST_EMPTY;
        if (method === 'org.request') {
          return new Promise((resolve) => {
            resolveReq = resolve;
          });
        }
        return {};
      });
      const source = createOrgLiveSourceForPort(port);
      const view = render(
        <OrgDomainProvider source={source}>
          <FixtureApp dataMode="fixture" firstRunMode="complete" />
        </OrgDomainProvider>,
      );

      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '组织' }));
      });
      await act(async () => {
        await Promise.resolve();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '邀请' }));
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '申请加入' }));
      });
      await act(async () => {
        fireEvent.change(screen.getByLabelText(/^组织地址/, { selector: 'input' }), {
          target: { value: SAMPLE_ADDRESS },
        });
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '申请加入' }));
      });

      view.unmount();
      await act(async () => {
        resolveReq(SAMPLE_JOIN_RESULT);
        await Promise.resolve();
      });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('MINOR-1: useCountdown returns positive remaining ms on the very first render when targetMs changes from null to future', () => {
    vi.useFakeTimers();
    try {
      const seen: number[] = [];
      function Probe({ target }: { readonly target: number | null }) {
        const value = useCountdown(target);
        seen.push(value);
        return <output>{value}</output>;
      }
      const { rerender } = render(<Probe target={null} />);
      expect(seen.at(-1)).toBe(0);
      seen.length = 0;

      const future = Date.now() + 5000;
      rerender(<Probe target={future} />);
      expect(seen[0]).toBeGreaterThan(0);
      expect(seen.includes(0)).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('org request mailbox: accept requests policy switch', () => {
  it('reads acceptRequests[org] from org.network, toggles via org.request_policy.set, and trusts returned accept value', async () => {
    let callCount = 0;
    const port = fakePort((method, params) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      if (method === 'org.request_policy.set') {
        callCount += 1;
        return { org: params.org, accept: callCount === 1 ? false : true };
      }
      return {};
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(user, '设置');

    const toggle = await screen.findByRole('switch', { name: /接受申请/ });
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByText('已开启')).toBeInTheDocument();

    await user.click(toggle);
    expect(callsFor(port, 'org.request_policy.set')).toEqual([
      { method: 'org.request_policy.set', params: { org: 'group-mobe-dev', accept: false } },
    ]);
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'));
    expect(screen.getByText('已关闭')).toBeInTheDocument();

    await user.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'));
    expect(screen.getByText('已开启')).toBeInTheDocument();
  });

  it('displays 状态未知 when acceptRequests key is missing and hides control from regular member', async () => {
    const port = fakePort((method, params) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({});
      if (method === 'org.request_policy.set') {
        return { org: params.org, accept: params.accept };
      }
      return {};
    });
    const { user } = renderLive(port);
    await openRail(user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(user, '设置');

    expect(await screen.findByText('状态未知')).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /接受申请/ })).toBeNull();
    const enableBtn = screen.getByRole('button', { name: '开启接受申请' });
    const disableBtn = screen.getByRole('button', { name: '关闭接受申请' });
    expect(enableBtn).toBeInTheDocument();
    expect(disableBtn).toBeInTheDocument();

    await user.click(enableBtn);
    expect(callsFor(port, 'org.request_policy.set')).toEqual([
      { method: 'org.request_policy.set', params: { org: 'group-mobe-dev', accept: true } },
    ]);
    const toggle = await screen.findByRole('switch', { name: /接受申请/ });
    expect(toggle).toHaveAttribute('aria-checked', 'true');

    await user.click(screen.getByLabelText('查看组织'));
    await user.click(screen.getByRole('option', { name: 'acme-lab' }));
    expect(screen.getByRole('heading', { name: 'acme-lab' })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /接受申请/ })).toBeNull();
    expect(screen.queryByRole('button', { name: '开启接受申请' })).toBeNull();
  });

  it('separates policy permission failure and unknown outcome without mutating displayed switch state', async () => {
    const failPort = fakePort((method) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      if (method === 'org.request_policy.set') {
        throw new DomainError(
          'ORG_ACTION_NOT_AUTHORIZED',
          'permission denied',
          null,
          diagnostics('dispatched', 'org.request_policy.set'),
        );
      }
      return {};
    });
    const first = renderLive(failPort);
    await openRail(first.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(first.user, '设置');
    const toggle = await first.user.click(await screen.findByRole('switch', { name: /接受申请/ })).then(() =>
      screen.getByRole('switch', { name: /接受申请/ }),
    );
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/权限/);
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    first.view.unmount();

    const unknownPort = fakePort((method) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      if (method === 'org.request_policy.set') {
        throw new TransportError(
          'timeout',
          'REQUEST_TIMEOUT',
          'timed out',
          diagnostics('unknown', 'org.request_policy.set'),
        );
      }
      return {};
    });
    const second = renderLive(unknownPort);
    await openRail(second.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(second.user, '设置');
    await second.user.click(await screen.findByRole('switch', { name: /接受申请/ }));
    const status = await screen.findByText(/结果未知/);
    expect(status.closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('switch', { name: /接受申请/ })).toHaveAttribute('aria-checked', 'true');
  });

  it('gates org.address, org.request, and org.request_policy.set on method access catalog', async () => {
    const access = (method: string) =>
      method === 'org.address' || method === 'org.request' || method === 'org.request_policy.set'
        ? { available: false as const, code: 'METHOD_NOT_FOUND' }
        : { available: true as const };

    expect(orgMethodRefusal(access, 'getOrgAddress' as never)).toEqual({
      code: 'METHOD_NOT_FOUND',
      source: 'org.address',
    });
    expect(orgMethodRefusal(access, 'requestJoin' as never)).toEqual({
      code: 'METHOD_NOT_FOUND',
      source: 'org.request',
    });
    expect(orgMethodRefusal(access, 'setRequestPolicy' as never)).toEqual({
      code: 'METHOD_NOT_FOUND',
      source: 'org.request_policy.set',
    });

    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      return {};
    });
    const { user } = renderLive(port, access);
    await openRail(user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(user, '邀请');
    await user.click(screen.getByRole('button', { name: '显示组织地址' }));
    await waitFor(() => expectUnavailableToast('显示组织地址暂不可用。'));
    expect(callsFor(port, 'org.address')).toHaveLength(0);
  });

  it('MAJOR-3: rejects mismatched result.org in org.address and org.request_policy.set as unknown shape error', async () => {
    const mismatchAddressApi = createOrgRequestApiForPort(
      fakePort(() => ({ ...SAMPLE_ADDRESS_RESULT, org: 'group-other-org' })),
    );
    await expect(mismatchAddressApi.address('group-mobe-dev')).rejects.toMatchObject({
      name: OrgResultShapeError.name,
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });

    const mismatchPolicyApi = createOrgRequestApiForPort(
      fakePort(() => ({ org: 'group-other-org', accept: false })),
    );
    await expect(mismatchPolicyApi.setRequestPolicy('group-mobe-dev', false)).rejects.toMatchObject({
      name: OrgResultShapeError.name,
      code: ORG_RESULT_INVALID,
      dispatch: 'unknown',
    });
  });

  it('MAJOR-3: prevents in-flight loadOrgDetail from reverting setRequestPolicy and preserves confirmed value when detail loads without key', async () => {
    let resolveNetwork!: (value: unknown) => void;
    let networkCall = 0;
    const port = fakePort((method, params) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.network') {
        networkCall += 1;
        if (networkCall === 1) return networkResult({ 'group-mobe-dev': true });
        if (networkCall === 2) {
          return new Promise((resolve) => {
            resolveNetwork = resolve;
          });
        }
        return networkResult({});
      }
      if (method === 'org.request_policy.set') {
        return { org: params.org, accept: params.accept };
      }
      return {};
    });

    const source = createOrgLiveSourceForPort(port);
    let snap = source.initial;
    const gateway = source.createGateway({
      get: () => snap,
      update: (next) => {
        snap = next(snap);
      },
    });
    await gateway.refresh(null);
    expect(snap.details['group-mobe-dev']?.acceptRequests).toBe(true);

    const inFlightLoad = gateway.loadOrgDetail('group-mobe-dev');
    const setRes = await gateway.setRequestPolicy!('group-mobe-dev', false);
    expect(setRes).toEqual({ kind: 'ok', value: { org: 'group-mobe-dev', accept: false } });
    expect(snap.details['group-mobe-dev']?.acceptRequests).toBe(false);

    resolveNetwork(networkResult({ 'group-mobe-dev': true }));
    await inFlightLoad;
    expect(snap.details['group-mobe-dev']?.acceptRequests).toBe(false);

    await gateway.loadOrgDetail('group-mobe-dev');
    expect(snap.details['group-mobe-dev']?.acceptRequests).toBe(false);
  });

  it('MINOR-2 & NIT-1: covers policy RATE_LIMITED cooldown, all error codes, opposite returned accept, double-click/org-switch guards, and single-button loading', async () => {
    const policyCodes: readonly [string, RegExp][] = [
      ['INVALID_ARGUMENT', /参数/],
      ['unknown-space', /空间/],
      ['AUTHORITY_UNREACHABLE', /权威设备/],
      ['IDENTITY_CONFLICT', /身份/],
      ['IDENTITY_UNBOUND', /未绑定/],
      ['SERVICE_UNAVAILABLE', /离线|稍后再试/],
    ];
    for (const [code, pattern] of policyCodes) {
      const errPort = fakePort(() => {
        throw new DomainError(code, `raw-${code}`, null, diagnostics('dispatched', 'org.request_policy.set'));
      });
      const source = createOrgLiveSourceForPort(errPort);
      let snap = source.initial;
      const gw = source.createGateway({ get: () => snap, update: (fn) => { snap = fn(snap); } });
      const res = await gw.setRequestPolicy!('group-mobe-dev', true);
      expect(res, code).toMatchObject({ kind: 'failed', code });
      if (res.kind === 'failed') {
        expect(res.message, code).toMatch(pattern);
        expect(res.message, code).not.toBe(`raw-${code}`);
      }
    }

    let resolvePolicy!: (value: unknown) => void;
    const unknownBtnPort = fakePort((method) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.network') return networkResult({});
      if (method === 'org.request_policy.set') {
        return new Promise((resolve) => {
          resolvePolicy = resolve;
        });
      }
      return {};
    });
    const first = renderLive(unknownBtnPort);
    await openRail(first.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(first.user, '设置');
    const enableBtn = await screen.findByRole('button', { name: '开启接受申请' });
    const disableBtn = screen.getByRole('button', { name: '关闭接受申请' });
    await first.user.click(enableBtn);
    expect(enableBtn).toHaveAttribute('aria-busy', 'true');
    expect(disableBtn).toBeDisabled();
    expect(disableBtn).not.toHaveAttribute('aria-busy', 'true');

    await first.user.click(screen.getByLabelText('查看组织'));
    await first.user.click(screen.getByRole('option', { name: 'acme-lab' }));
    resolvePolicy({ org: 'group-mobe-dev', accept: true });
    await waitFor(() => expect(callsFor(unknownBtnPort, 'org.request_policy.set')).toHaveLength(1));
    expect(screen.getByRole('heading', { name: 'acme-lab' })).toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: /接受申请/ })).toBeNull();
    first.view.unmount();

    let resolveDouble!: (value: unknown) => void;
    const oppositePort = fakePort((method) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
      if (method === 'org.request_policy.set') {
        return new Promise((resolve) => {
          resolveDouble = resolve;
        });
      }
      return {};
    });
    const second = renderLive(oppositePort);
    await openRail(second.user, '组织');
    expect(await screen.findByRole('heading', { name: 'mobe-dev' })).toBeInTheDocument();
    await openOrgTab(second.user, '设置');
    const toggle = await screen.findByRole('switch', { name: /接受申请/ });
    await second.user.click(toggle);
    await second.user.click(toggle);
    expect(callsFor(oppositePort, 'org.request_policy.set')).toHaveLength(1);
    resolveDouble({ org: 'group-mobe-dev', accept: true });
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    second.view.unmount();

    vi.useFakeTimers();
    try {
      const ratePort = fakePort((method) => {
        if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
        if (method === 'org.network') return networkResult({ 'group-mobe-dev': true });
        if (method === 'org.request_policy.set') {
          throw new DomainError(
            'RATE_LIMITED',
            'too many policy updates',
            { retryAfterMs: 4000 },
            diagnostics('dispatched', 'org.request_policy.set'),
          );
        }
        return {};
      });
      const source = createOrgLiveSourceForPort(ratePort);
      render(
        <OrgDomainProvider source={source}>
          <FixtureApp dataMode="fixture" firstRunMode="complete" />
        </OrgDomainProvider>,
      );
      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: '组织' }));
      });
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });
      await act(async () => {
        fireEvent.click(screen.getByRole('tab', { name: '设置' }));
      });
      const rateToggle = screen.getByRole('switch', { name: /接受申请/ });
      await act(async () => {
        fireEvent.click(rateToggle);
        await Promise.resolve();
      });
      expect(screen.getByRole('alert')).toHaveTextContent(/过于频繁/);
      expect(rateToggle).toBeDisabled();
      expect(rateToggle).toHaveAttribute('aria-checked', 'true');

      await act(async () => {
        vi.advanceTimersByTime(4500);
      });
      expect(rateToggle).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  });
});

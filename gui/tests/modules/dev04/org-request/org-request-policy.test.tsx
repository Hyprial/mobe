/**
 * Decision record (dev-org-request & NIT-R1, 2026-12-09):
 * - Covers org.request_policy.set switch backed by org.network acceptRequests[org],
 *   missing-key unknown state, permission/unknown failure isolation, catalog
 *   gating, result.org validation, in-flight loadOrgDetail race protection,
 *   RATE_LIMITED cooldown, double-click/org-switch guards, and single-button loading.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { DomainError, TransportError } from '../../../../src/client';
import { orgMethodRefusal } from '../../../../src/features/org/impl/api/method-access';
import {
  ORG_RESULT_INVALID,
  OrgResultShapeError,
} from '../../../../src/features/org/impl/api/org-request-api';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
} from '../../../support/org-backend';
import { expectUnavailableToast } from '../../../support/notify-harness';
import { stubRadixPointerApis } from '../org-render';
import {
  LIST_OWNER_AND_MEMBER,
  LIST_TWO_OWNED_ORGS,
  SAMPLE_ADDRESS_RESULT,
  callsFor,
  diagnostics,
  fakePort,
  networkResult,
  renderLive,
  openManage,
} from './helpers';

beforeAll(stubRadixPointerApis);

describe('org request mailbox: accept requests policy switch', () => {
  it('keeps requests closed and reports the account mailbox limit without a second submission', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return networkResult({ 'group-mobe-dev': false });
      if (method === 'org.request_policy.set') {
        throw new DomainError(
          'ORG_MAILBOX_LIMIT_REACHED',
          'private details',
          null,
          diagnostics('dispatched', 'org.request_policy.set'),
        );
      }
      return {};
    });
    const { user } = await renderLive(port);
    openManage();
    const toggle = await screen.findByRole('switch', { name: /接受申请/ });
    await user.click(toggle);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('账号的邀请和申请信箱已达上限');
    expect(alert).toHaveTextContent('确认没有待处理申请后关闭「接受申请」');
    expect(alert).toHaveTextContent('不会撤销邀请链接');
    expect(alert).not.toHaveTextContent(/离线|无法连接|private details/);
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(callsFor(port, 'org.request_policy.set')).toHaveLength(1);
  });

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
    const { user } = await renderLive(port);
    openManage();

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
    const { user } = await renderLive(port);
    openManage();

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

    openManage('group-acme-lab');
    expect(await screen.findByRole('heading', { name: '管理组织 · acme-lab' })).toBeInTheDocument();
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
    const first = await renderLive(failPort);
    openManage();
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
    const second = await renderLive(unknownPort);
    openManage();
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
    const { user } = await renderLive(port, access);
    openManage();
    await user.click(screen.getByRole('button', { name: '显示组织地址' }));
    await waitFor(() => expectUnavailableToast('显示组织地址暂不可用。'));
    expect(callsFor(port, 'org.address')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '关闭提示' }));

    const toggle = await screen.findByRole('switch', { name: '接受申请' });
    await user.click(toggle);
    await waitFor(() => expectUnavailableToast('接受申请暂不可用。'));
    expect(callsFor(port, 'org.request_policy.set')).toHaveLength(0);
    expect(toggle).toHaveAttribute('aria-checked', 'true');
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

  it('publishes the first detail after a policy write while preserving the acknowledged policy', async () => {
    const org = 'group-acme-lab';
    let finishNetwork!: (value: unknown) => void;
    const port = fakePort((method, params) => {
      if (method === 'org.list') return LIST_TWO_OWNED_ORGS;
      if (method === 'org.network') {
        if (params.org !== org) return networkResult({});
        return new Promise((resolve) => { finishNetwork = resolve; });
      }
      if (method === 'org.request_policy.set') return { org: params.org, accept: true };
      return {};
    });
    const source = createOrgLiveSourceForPort(port);
    let snapshot = source.initial;
    const gateway = source.createGateway({
      get: () => snapshot,
      update: (next) => { snapshot = next(snapshot); },
    });
    await gateway.refresh(null);
    expect(snapshot.details[org]).toBeUndefined();

    const detailRead = gateway.loadOrgDetail(org);
    expect(await gateway.setRequestPolicy!(org, true)).toEqual({ kind: 'ok', value: { org, accept: true } });
    finishNetwork(networkResult({ [org]: false }));
    await detailRead;
    expect(snapshot.details[org]).toMatchObject({ acceptRequests: true });

    const laterRead = gateway.loadOrgDetail(org);
    await waitFor(() => expect(callsFor(port, 'org.network')).toHaveLength(3));
    finishNetwork(networkResult({ [org]: false }));
    await laterRead;
    expect(snapshot.details[org]?.acceptRequests).toBe(false);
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

  it('says that the login service is busy only when the daemon names it', async () => {
    const port = fakePort((method) => {
      throw new DomainError('unavailable', 'raw', { leg: 'login-busy' }, diagnostics('dispatched', method));
    });
    const source = createOrgLiveSourceForPort(port);
    let snap = source.initial;
    const gw = source.createGateway({ get: () => snap, update: (fn) => { snap = fn(snap); } });
    for (const result of [await gw.setRequestPolicy!('group-mobe-dev', true), await gw.createInvite('group-mobe-dev', true)]) {
      expect(result).toMatchObject({
        kind: 'failed', code: 'LOGIN_SERVICE_BUSY', message: '登录服务繁忙，请稍后再试',
      });
    }
  });

  it.each([
    [{ phase: 'mailbox', reason: 'timeout' }, /申请服务暂时离线/],
    [{ phase: 'token', reason: 'refused' }, /^申请服务暂时离线，请稍后再试。$/],
    [{ phase: 'local-state', reason: 'unavailable' }, /本机处理.*mobe doctor/],
    [{ phase: 'daemon', reason: 'unexpected' }, /本机处理.*mobe doctor/],
    [null, /申请服务暂时离线/],
  ])('names the failing side for a mailbox failure with data %j', async (data, pattern) => {
    const port = fakePort((method) => {
      throw new DomainError('SERVICE_UNAVAILABLE', 'raw', data, diagnostics('dispatched', method));
    });
    const source = createOrgLiveSourceForPort(port);
    let snap = source.initial;
    const gw = source.createGateway({ get: () => snap, update: (fn) => { snap = fn(snap); } });
    for (const result of [await gw.setRequestPolicy!('group-mobe-dev', true), await gw.createInvite('group-mobe-dev', true)]) {
      expect(result).toMatchObject({ kind: 'failed', code: 'SERVICE_UNAVAILABLE' });
      if (result.kind === 'failed') {
        expect(result.message).toMatch(pattern);
        expect(result.message).not.toMatch(/繁忙|登录/);
      }
    }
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
    const first = await renderLive(unknownBtnPort);
    openManage();
    const enableBtn = await screen.findByRole('button', { name: '开启接受申请' });
    const disableBtn = screen.getByRole('button', { name: '关闭接受申请' });
    await first.user.click(enableBtn);
    expect(enableBtn).toHaveAttribute('aria-busy', 'true');
    expect(disableBtn).toBeDisabled();
    expect(disableBtn).not.toHaveAttribute('aria-busy', 'true');

    openManage('group-acme-lab');
    resolvePolicy({ org: 'group-mobe-dev', accept: true });
    await waitFor(() => expect(callsFor(unknownBtnPort, 'org.request_policy.set')).toHaveLength(1));
    expect(await screen.findByRole('heading', { name: '管理组织 · acme-lab' })).toBeInTheDocument();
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
    const second = await renderLive(oppositePort);
    openManage();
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
      await renderLive(ratePort);
      await act(async () => openManage());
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

it('shows the authority devices and sends one owner policy change', async () => {
  let policy = 'owner-grant';
  const port = fakePort((method, params) => {
    if (method === 'org.list') return {
      ...LIST_OWNER_AND_MEMBER,
      orgs: [{
        ...LIST_OWNER_AND_MEMBER.orgs[0],
        authority: {
          policy, authorities: ['node-1', 'node-2'], eligibleDevices: ['node-1', 'node-2'],
          syncState: 'ready', localRole: 'authority', leaseRemainingSeconds: null,
        },
      }],
    };
    if (method === 'org.network') return networkResult({});
    if (method === 'org.authority.configure') {
      policy = String(params.policy);
      return { org: params.org, policy, authorities: ['node-1', 'node-2'] };
    }
    return {};
  });
  const { user } = await renderLive(port);
  openManage();
  expect(await screen.findByText('授权设备')).toBeInTheDocument();
  expect(screen.getByText('node-2')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '允许同账号设备自动授权' }));
  await waitFor(() => expect(callsFor(port, 'org.authority.configure')).toEqual([
    { method: 'org.authority.configure', params: { org: 'group-mobe-dev', policy: 'same-account-auto' } },
  ]));
  expect(await screen.findByRole('button', { name: '改为手动授权' })).toBeInTheDocument();
});

describe('org request mailbox: invitation-required notice', () => {
  const org = 'group-mobe-dev';
  const notice = '这个组织暂时需要邀请才能加入';

  async function manageWith(network: () => unknown) {
    const port = fakePort((method, params) => {
      if (method === 'org.list') return LIST_OWNER_AND_MEMBER;
      if (method === 'org.network') return network();
      if (method === 'org.request_policy.set') return { org: params.org, accept: params.accept };
      return {};
    });
    const rendered = await renderLive(port);
    openManage();
    await screen.findByRole('heading', { name: '接受申请' });
    await waitFor(() => expect(callsFor(port, 'org.network').length).toBeGreaterThan(0));
    return rendered;
  }

  it('shows a plain notice when requestMailboxOpen is false and clears it once requests are enabled', async () => {
    const { user } = await manageWith(() => networkResult({ [org]: false }, { [org]: false }));
    expect(await screen.findByText(notice)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    await user.click(screen.getByRole('switch', { name: /接受申请/ }));
    await waitFor(() => expect(screen.queryByText(notice)).toBeNull());
  });

  it.each([
    ['the mailbox is open', { [org]: true }],
    ['the key is missing', {}],
    ['the daemon does not report it', undefined],
  ])('shows no notice when %s', async (_case, open) => {
    await manageWith(() => networkResult({ [org]: false }, open));
    expect(await screen.findByText('已关闭')).toBeInTheDocument();
    expect(screen.queryByText(notice)).toBeNull();
  });

  it('shows no notice when org.network cannot be read', async () => {
    await manageWith(() => {
      throw new TransportError('timeout', 'REQUEST_TIMEOUT', 'timed out', diagnostics('unknown', 'org.network'));
    });
    expect(await screen.findByText('状态未知')).toBeInTheDocument();
    expect(screen.queryByText(notice)).toBeNull();
  });
});

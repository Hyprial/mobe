/**
 * Decision record (dev-org-request & NIT-R1, 2026-12-09):
 * - Covers org.request_policy.set switch backed by org.network acceptRequests[org],
 *   missing-key unknown state, permission/unknown failure isolation, catalog
 *   gating, result.org validation, in-flight loadOrgDetail race protection,
 *   RATE_LIMITED cooldown, double-click/org-switch guards, and single-button loading.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DomainError, TransportError } from '../../../../src/client';
import { FixtureApp } from '../../../../src/dev/FixtureApp';
import { OrgDomainProvider } from '../../../../src/features/org/impl/domain/context';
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
import { openOrgTab, openRail, stubRadixPointerApis } from '../org-render';
import {
  LIST_OWNER_AND_MEMBER,
  LIST_TWO_OWNED_ORGS,
  SAMPLE_ADDRESS_RESULT,
  callsFor,
  diagnostics,
  fakePort,
  networkResult,
  renderLive,
} from './helpers';

beforeAll(stubRadixPointerApis);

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

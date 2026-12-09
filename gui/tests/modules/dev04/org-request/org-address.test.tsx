/**
 * Decision record (dev-org-request & NIT-R1, 2026-12-09):
 * - Covers P2 mailbox API contract shape validation and org.address display,
 *   clipboard copy, non-leakage, org-switch/unmount clearing, and error mapping.
 */
import { screen, waitFor, within } from '@testing-library/react';
import { DomainError, TransportError } from '../../../../src/client';
import { ORG_COPY } from '../../../../src/features/org/impl/domain/copy';
import {
  ORG_RESULT_INVALID,
  OrgResultShapeError,
} from '../../../../src/features/org/impl/api/org-request-api';
import {
  createOrgLiveSourceForPort,
  createOrgRequestApiForPort,
} from '../../../support/org-backend';
import { openOrgTab, openRail, stubRadixPointerApis } from '../org-render';
import {
  LIST_OWNER_AND_MEMBER,
  LIST_TWO_OWNED_ORGS,
  SAMPLE_ADDRESS,
  SAMPLE_ADDRESS_RESULT,
  SAMPLE_JOIN_RESULT,
  callsFor,
  diagnostics,
  fakePort,
  networkResult,
  renderLive,
} from './helpers';

beforeAll(stubRadixPointerApis);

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

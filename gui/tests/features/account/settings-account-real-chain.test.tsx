/**
 * Settings account real chain: the connected GeneratedClient port composed into
 * the settings hook, as `capabilities.tsx` does for the product page.
 *
 * Pinned here: a confirmed logout must move the displayed snapshot to the
 * status receipt (never keep the stale owner); refresh stays usable while a
 * cancellation is unconfirmed; an unknown-state retry must project an explicit
 * status instead of failing silently; relogin keeps using the same client;
 * DAEMON_NOT_READY from the unassembled logout custody shows as a typed,
 * honest failure (backend work package, recorded BLOCKED for the container).
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DomainError, type MethodAccess } from '../../../src/client';
import { createConnectedAccountPort, useAccountSettings } from '../../../src/features/account';
import { type AccountActions, type AccountSnapshot } from '../../../src/features/account';
import type { GeneratedClient } from '../../../src/client/generated';
import type { OnboardingStatusResult } from '../../../src/client/generated/types';
import { stubAccountActions } from '../../support/account-actions';

type AccountClient = Pick<GeneratedClient, 'auth' | 'onboarding'>;
const asClient = (client: FakeClient) => client as unknown as AccountClient;
const asStatus = (value: object) => value as unknown as OnboardingStatusResult;

const OWNER = 'chain-owner@agents.mobe.local';
const OWNER_RENEWED = 'chain-renewed@agents.mobe.local';

const allowAll: MethodAccess = () => ({ available: true });

interface FakeClient {
  onboarding: { status: ReturnType<typeof vi.fn> };
  auth: {
    login: { begin: ReturnType<typeof vi.fn> };
    operation: { get: ReturnType<typeof vi.fn>; cancel: ReturnType<typeof vi.fn> };
    relogin: ReturnType<typeof vi.fn>;
    logout: ReturnType<typeof vi.fn>;
  };
}

function fakeClient(): FakeClient {
  return {
    onboarding: { status: vi.fn() },
    auth: {
      login: { begin: vi.fn() },
      operation: { get: vi.fn(), cancel: vi.fn() },
      relogin: vi.fn(),
      logout: vi.fn(),
    },
  };
}

function statusReceipt(overrides: Partial<OnboardingStatusResult> = {}) {
  return asStatus({
    ok: true, authenticated: false, deviceReady: true, initialized: true,
    nextActions: [], operations: [], owner: null, phase: 'serving',
    ...overrides,
  });
}

const signedOut = statusReceipt();
const pendingLoginStatus = statusReceipt({
  operations: [{ kind: 'login', operationId: 'op-1', receiptId: null, state: 'pending' }],
});

function loginReceipt(
  state: 'pending' | 'authenticated' | 'cancelled',
  operationId = 'op-1',
  owner: string | null = null,
) {
  return {
    ok: true,
    operation: {
      kind: 'login' as const,
      operationId,
      owner: state === 'authenticated' ? owner : null,
      receiptId: state === 'authenticated' ? 'receipt-1' : null,
      state,
      verification: {
        expiresAt: new Date(Date.now() + 300_000).toISOString(),
        intervalSeconds: 5,
        userCode: 'CODE',
        verificationUri: 'https://auth.example/device',
      },
    },
  };
}

const beginPending = (operationId = 'op-1') => ({
  ok: true, operationId, intent: 'login', owner: null, state: 'pending', verification: null,
});

const acceptedLogout = (operationId = 'op-logout') => ({
  ok: true, operationId, receiptId: 'r-logout', loggedOut: false,
  issuerRevocation: 'not-attempted', nextAction: 'poll', removed: [], state: 'accepted',
});

const completedLogout = (failure: null | { reason: string }) => ({
  ok: true,
  operation: {
    kind: 'logout' as const, operationId: 'op-logout', owner: null, receiptId: 'r-logout',
    removed: [], state: 'completed' as const, failure,
  },
});

function dispatchDiagnostics(method: string) {
  return {
    method,
    requestId: null,
    status: null,
    dispatch: 'dispatched' as const,
    catalogDigest: null,
    attempts: 1,
    startedAt: 0,
    durationMs: 0,
  } as const;
}

function chainActions(client: FakeClient): { client: FakeClient; actions: AccountActions } {
  const port = createConnectedAccountPort(asClient(client), allowAll);
  return { client, actions: { ...stubAccountActions(), ...port.actions } };
}

async function mountedHook(actions: AccountActions) {
  const { result } = renderHook(() => useAccountSettings(actions));
  await act(async () => {});
  return result;
}

describe('settings account real chain (port + hook)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(1_000_000));
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const ipcTimeout = (method: string) => new DomainError('IPC_TIMEOUT', 'timed out', null, {
    ...dispatchDiagnostics(method), dispatch: 'unknown', status: 504,
  });

  it('refreshes an unavailable account when the visible shell regains focus', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(statusReceipt({ authenticated: true, owner: OWNER }));
    const result = await mountedHook(actions);
    expect(result.current.snapshot.account.status).toBe('unavailable');

    await act(async () => {
      window.dispatchEvent(new Event('focus'));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });
    expect(client.onboarding.status).toHaveBeenCalledTimes(2);
  });

  it.each(['auth.login.begin', 'auth.operation.get'])('holds the original request after %s times out until a status read succeeds', async method => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status.mockResolvedValueOnce(signedOut)
      .mockRejectedValueOnce(ipcTimeout('onboarding.status')).mockResolvedValue(pendingLoginStatus);
    if (method === 'auth.login.begin') client.auth.login.begin.mockRejectedValueOnce(ipcTimeout(method));
    else {
      client.auth.login.begin.mockResolvedValue(beginPending());
      client.auth.operation.get.mockRejectedValueOnce(ipcTimeout(method));
    }
    const result = await mountedHook(actions);
    await act(async () => { await result.current.run('login'); });
    const timeout = result.current.snapshot.account;
    await act(async () => { await result.current.retry(); });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(timeout).toMatchObject({ message: expect.stringContaining('刷新账号状态') });
    expect(client.auth.relogin).not.toHaveBeenCalled();
    client.auth.operation.get.mockResolvedValue(loginReceipt('pending'));
    await act(async () => { await result.current.run('read'); });
    expect(result.current.snapshot.pendingLogin?.operationId).toBe('op-1');
    expect(result.current.snapshot.account).toMatchObject({ status: 'unknown', pendingAuthorization: { userCode: 'CODE' } });
    expect(client.auth.operation.get.mock.calls.every(([args]) => args.operationId === 'op-1')).toBe(true);
    expect(client.auth.operation.cancel).not.toHaveBeenCalled();
  });

  it('uses the committed account after a query timeout without starting another login', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status.mockResolvedValueOnce(signedOut)
      .mockResolvedValue(statusReceipt({ authenticated: true, owner: OWNER, username: 'current' }));
    client.auth.login.begin.mockResolvedValue(beginPending());
    client.auth.operation.get.mockRejectedValueOnce(ipcTimeout('auth.operation.get'));
    const result = await mountedHook(actions);
    await act(async () => { await result.current.run('login'); });
    expect(result.current.snapshot.account).toEqual({ status: 'authenticated', owner: OWNER, username: 'current' });
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.operation.get).toHaveBeenCalledTimes(1);
    expect(client.auth.relogin).not.toHaveBeenCalled();
  });

  it('keeps reauthorization instructions on refresh only after login has failed', async () => {
    const { client, actions } = chainActions(fakeClient());
    const terminal = statusReceipt({
      operations: [{ kind: 'login', operationId: 'op-1', state: 'failed', receiptId: null }],
    });
    client.onboarding.status.mockResolvedValueOnce(signedOut).mockResolvedValueOnce(terminal)
      .mockResolvedValueOnce(terminal).mockResolvedValue(statusReceipt({ authenticated: true, owner: OWNER }));
    client.auth.login.begin.mockResolvedValueOnce(beginPending()).mockResolvedValueOnce(beginPending('new'));
    client.auth.operation.get.mockRejectedValueOnce(ipcTimeout('auth.operation.get'))
      .mockResolvedValueOnce(loginReceipt('authenticated', 'new', OWNER));
    const result = await mountedHook(actions);
    await act(async () => { await result.current.run('login'); });
    const failure = result.current.snapshot.account;
    expect(failure).toMatchObject({ status: 'failed', message: expect.stringMatching(/登录 mobe.*新.*核对账号.*批准/) });
    await act(async () => { await result.current.run('read'); });
    expect(result.current.snapshot.account).toEqual(failure);
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.operation.get).toHaveBeenCalledTimes(1);
    await act(async () => { await result.current.retry(); });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(2);
    const [first, second] = client.auth.login.begin.mock.calls;
    expect(second[0].operationKey).not.toEqual(first[0].operationKey);
    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });
  });

  it('never exposes an operation id or replaces a login after a receipt timeout', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.auth.login.begin.mockResolvedValue(beginPending('opaque-login-id'));
    client.auth.operation.get.mockRejectedValue(ipcTimeout('auth.operation.get'));
    const login = () => actions.authenticateAccount!({ account: '', token: '' }, 'login');
    for (const reply of [await login(), await login(), await actions.readLoginOperation!('opaque-login-id')]) {
      expect(reply).toMatchObject({ status: 'unknown', message: expect.stringContaining('刷新账号状态') });
      expect(reply).not.toMatchObject({ message: expect.stringContaining('opaque-login-id') });
    }
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.operation.get).toHaveBeenCalledTimes(2);
  });

  it('retains a verified account conflict across status reads for the same failed login only', async () => {
    const { client, actions } = chainActions(fakeClient());
    const terminal = (operationId: string) => statusReceipt({
      operations: [{ kind: 'login', operationId, state: 'failed', receiptId: null }],
    });
    client.onboarding.status.mockResolvedValueOnce(signedOut).mockResolvedValueOnce(terminal('op-1'))
      .mockResolvedValueOnce(terminal('op-1')).mockResolvedValue(terminal('other'));
    client.auth.login.begin.mockResolvedValue(beginPending());
    const message = '本机已绑定其他账号，请先核对原账号。';
    client.auth.operation.get.mockResolvedValue({
      ok: true, operation: { ...loginReceipt('pending').operation, state: 'failed', verification: null,
        error: { code: 'IDENTITY_CONFLICT', message } },
    });
    const result = await mountedHook(actions);
    await act(async () => { await result.current.run('login'); });
    expect(result.current.snapshot.account).toEqual({ status: 'failed', retryable: false, message });
    await act(async () => { await result.current.run('read'); });
    expect(result.current.snapshot.account).toEqual({ status: 'failed', retryable: false, message });
    await act(async () => { await result.current.run('read'); });
    expect(result.current.snapshot.account).not.toMatchObject({ message });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.operation.get).toHaveBeenCalledTimes(1);
  });

  it('keeps a pre-verification failure actionable until the user requests another login', async () => {
    const { client, actions } = chainActions(fakeClient());
    const rejected = statusReceipt({
      operations: [{ kind: 'login', operationId: 'old', receiptId: null, state: 'failed' }],
    });
    client.onboarding.status
      .mockResolvedValueOnce(signedOut)
      .mockResolvedValueOnce(rejected)
      .mockResolvedValueOnce(rejected)
      .mockResolvedValue(statusReceipt({ authenticated: true, owner: OWNER }));
    client.auth.login.begin
      .mockRejectedValueOnce(new DomainError(
        'IDENTITY_SOURCE_UNAVAILABLE', 'controlled issuer offline', {}, dispatchDiagnostics('auth.login.begin'),
      ))
      .mockResolvedValueOnce(beginPending('new'));
    client.auth.operation.get.mockResolvedValue(loginReceipt('authenticated', 'new', OWNER));
    const result = await mountedHook(actions);
    await act(async () => { await result.current.run('login'); });
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
    expect(result.current.snapshot.account).toMatchObject({
      status: 'failed', retryable: true, message: '未能获取授权页，请检查网络或登录服务后重试。',
    });
    await act(async () => { await result.current.run('read'); });
    expect(result.current.snapshot.account).not.toMatchObject({ message: expect.stringContaining('账号冲突') });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.operation.get).not.toHaveBeenCalled();
    await act(async () => { await result.current.retry(); });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(2);
    const [first, second] = client.auth.login.begin.mock.calls;
    expect(second[0].operationKey).not.toEqual(first[0].operationKey);
    expect(client.auth.operation.get).toHaveBeenCalledWith({ operationId: 'new' }, expect.anything());
    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });
  });

  it.each([false, true])('blocks another begin until status resolves an unavailable issuer, relogin=%s', async (relogin) => {
    const { client, actions } = chainActions(fakeClient());
    const status = relogin ? statusReceipt({ authenticated: true, owner: OWNER }) : signedOut;
    client.onboarding.status.mockResolvedValueOnce(status).mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(statusReceipt({
        operations: [{ kind: 'login', operationId: 'pending-after-error', state: 'unknown', receiptId: null }],
      }));
    const begin = relogin ? client.auth.relogin : client.auth.login.begin;
    begin.mockRejectedValue(new DomainError(
      'IDENTITY_SOURCE_UNAVAILABLE', 'uncertain', {}, dispatchDiagnostics(relogin ? 'auth.relogin' : 'auth.login.begin'),
    ));
    const run = () => actions.authenticateAccount!({ account: '', token: '' }, 'login');
    await actions.getAccountState!();
    expect(await run()).toMatchObject({ status: 'unknown' });
    expect(await run()).toMatchObject({ status: 'unknown' });
    expect((await actions.getAccountState!()).account.status).toBe('unavailable');
    expect(await run()).toMatchObject({ status: 'unknown' });
    expect((await actions.getAccountState!()).pendingLogin?.operationId).toBe('pending-after-error');
    expect(await run()).toMatchObject({ status: 'unknown' });
    expect(client.auth.login.begin.mock.calls.length + client.auth.relogin.mock.calls.length).toBe(1);
  });

  it('keeps an uncertain begin on its receipt even if the issuer was unavailable', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status.mockResolvedValueOnce(signedOut).mockResolvedValue(statusReceipt({
      operations: [{ kind: 'login', operationId: 'unknown', receiptId: null, state: 'unknown' }],
    }));
    client.auth.login.begin.mockRejectedValue(new DomainError(
      'IDENTITY_SOURCE_UNAVAILABLE', 'uncertain', {}, dispatchDiagnostics('auth.login.begin'),
    ));
    client.auth.operation.get.mockResolvedValue({
      ok: true, operation: { ...loginReceipt('pending', 'unknown').operation, state: 'unknown', verification: null },
    });
    const result = await mountedHook(actions);
    await act(async () => { await result.current.run('login'); });
    expect(result.current.snapshot.account.status).toBe('unknown');
    expect(result.current.snapshot.pendingLogin?.operationId).toBe('unknown');
    await act(async () => { await result.current.retry(); });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot.account.status).toBe('unknown');
  });

  it('lets the account page retry after a stopped unknown receipt is reconciled', async () => {
    vi.useRealTimers();
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValueOnce(statusReceipt({
        operations: [{ kind: 'login', operationId: 'op-stopped', receiptId: null, state: 'unknown' }],
      }))
      .mockResolvedValue(statusReceipt({ authenticated: true, owner: OWNER }));
    client.auth.operation.get
      .mockResolvedValueOnce({
        ok: true,
        operation: {
          kind: 'login', operationId: 'op-stopped', owner: null, receiptId: null,
          state: 'unknown', verification: null,
          completion: {
            stage: 'stopped',
            failure: { code: 'IDENTITY_SOURCE_UNAVAILABLE', message: 'the daemon stopped before the daemon was serving' },
            device: null, identity: null,
          },
        },
      })
      .mockResolvedValue(loginReceipt('authenticated', 'op-new', OWNER));
    client.auth.login.begin.mockResolvedValue(beginPending('op-new'));
    const result = await mountedHook(actions);

    await waitFor(() => expect(result.current.snapshot.account.status).toBe('failed'));
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
    await act(async () => { await result.current.retry(); });

    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });
  });

  it.each([true, false])('restores the pending login ahead of an old unknown receipt, old first=%s', async oldFirst => {
    const { client, actions } = chainActions(fakeClient());
    const old = { kind: 'login', operationId: 'op-old', receiptId: null, state: 'unknown' } as const;
    const pending = pendingLoginStatus.operations[0]!;
    client.onboarding.status.mockResolvedValue(statusReceipt({
      operations: oldFirst ? [old, pending] : [pending, old],
    }));
    client.auth.operation.get.mockResolvedValue(loginReceipt('pending'));
    const result = await mountedHook(actions);

    expect(result.current.snapshot.pendingLogin?.operationId).toBe(pending.operationId);
    expect(client.auth.operation.get.mock.calls.map(([request]) => request.operationId)).toEqual([pending.operationId]);
    expect(result.current.snapshot.account).toMatchObject({ status: 'unknown', pendingAuthorization: { userCode: 'CODE' } });
    await act(async () => { await result.current.retry(); });
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(client.auth.operation.cancel).not.toHaveBeenCalled();
  });

  it('does not direct the user to an absent verification page or start over from a pending receipt', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status.mockResolvedValue(pendingLoginStatus);
    client.auth.operation.get.mockResolvedValue({
      ok: true, operation: { ...loginReceipt('pending').operation, verification: null },
    });
    const result = await mountedHook(actions);
    expect(result.current.snapshot.account).toMatchObject({
      status: 'unknown', message: '尚未取得授权页，请刷新账号状态。',
    });
    await act(async () => { await result.current.retry(); });
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(result.current.snapshot.pendingLogin?.operationId).toBe('op-1');
  });

  it('refreshes the account snapshot from the status receipt after a confirmed logout', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValueOnce(statusReceipt({ authenticated: true, owner: OWNER }))
      .mockResolvedValueOnce(signedOut);
    client.auth.logout.mockResolvedValue(acceptedLogout());
    client.auth.operation.get.mockResolvedValue(completedLogout(null));
    const result = await mountedHook(actions);
    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });

    await act(async () => { await result.current.logout(); });

    expect(result.current.logoutState?.status).toBe('logged-out');
    expect(result.current.snapshot.account.status).toBe('unauthenticated');
    expect(client.onboarding.status.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('projects the status-read failure instead of keeping a stale authenticated display after logout', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValueOnce(statusReceipt({ authenticated: true, owner: OWNER }))
      .mockRejectedValueOnce(new Error('status read lost'));
    client.auth.logout.mockResolvedValue(acceptedLogout());
    client.auth.operation.get.mockResolvedValue(completedLogout(null));
    const result = await mountedHook(actions);

    await act(async () => { await result.current.logout(); });

    expect(result.current.logoutState?.status).toBe('logged-out');
    expect(result.current.snapshot.account.status).toBe('unavailable');
    expect(result.current.snapshot.account).not.toMatchObject({ owner: OWNER });
  });

  it('projects unknown when the post-logout status read rejects', async () => {
    const getAccountState = vi.fn()
      .mockResolvedValueOnce({ account: { status: 'authenticated', owner: OWNER }, device: { status: 'ready' } })
      .mockRejectedValueOnce(new Error('status read lost'));
    const actions: AccountActions = {
      ...stubAccountActions(),
      getAccountState,
      logoutAccount: async () => ({ status: 'logged-out', message: '本机登录已确认退出。' }),
    };
    const result = await mountedHook(actions);
    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });

    await act(async () => { await result.current.logout(); });

    expect(result.current.logoutState?.status).toBe('logged-out');
    expect(result.current.snapshot.account.status).toBe('unknown');
  });

  it('keeps refresh available while a cancellation is unconfirmed and re-reads the receipt', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValueOnce(signedOut)
      .mockResolvedValue(pendingLoginStatus);
    client.auth.login.begin.mockResolvedValue(beginPending());
    client.auth.operation.get.mockResolvedValue(loginReceipt('pending'));
    client.auth.operation.cancel.mockResolvedValue({ ok: true, cancelled: true, operationId: 'op-1', reason: 'outcome-unknown', state: 'pending' });
    const result = await mountedHook(actions);
    expect(result.current.snapshot.account.status).toBe('unauthenticated');

    act(() => { void result.current.run('login'); });
    await act(async () => {});
    const confirmed = await act(async () => result.current.cancel());
    expect(confirmed).toBe(false);
    const readsAfterCancel = client.onboarding.status.mock.calls.length;

    await act(async () => { await result.current.run('read'); });

    expect(client.onboarding.status.mock.calls.length).toBeGreaterThan(readsAfterCancel);
    expect(result.current.snapshot.account.status).toBe('unknown');
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
  });

  it('projects an explicit unavailable status when the unknown-state retry read fails', async () => {
    const authenticateAccount = vi.fn(async () => { throw new Error('begin lost'); });
    const getAccountState = vi.fn()
      .mockResolvedValueOnce({ account: { status: 'unauthenticated' }, device: { status: 'not-ready' } })
      .mockRejectedValueOnce(new Error('status read lost'));
    const actions: AccountActions = {
      ...stubAccountActions(),
      authenticateAccount,
      getAccountState,
    };
    const result = await mountedHook(actions);
    act(() => { void result.current.run('login'); });
    await act(async () => {});
    expect(result.current.snapshot.account.status).toBe('unknown');

    await act(async () => { void result.current.retry(); });
    await act(async () => {});

    expect(authenticateAccount).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot.account.status).toBe('unavailable');
    expect(result.current.snapshot.account.message).toContain('账号服务不可用');
  });

  it('falls through to the login action when no status read exists for an unknown state', async () => {
    const authenticateAccount = vi.fn(async () => ({ status: 'failed' as const, message: '授权未完成。', retryable: true }));
    const actions = stubAccountActions({ authenticateAccount });
    const result = await mountedHook(actions);
    expect(result.current.snapshot.account.status).toBe('unknown');

    await act(async () => { void result.current.retry(); });
    await act(async () => {});

    expect(authenticateAccount).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot.account.status).toBe('failed');
  });

  it('drives the login display through the one GeneratedClient port', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValueOnce(signedOut)
      .mockResolvedValue(statusReceipt({ authenticated: true, owner: OWNER }));
    client.auth.login.begin.mockResolvedValue(beginPending());
    client.auth.operation.get.mockResolvedValue(loginReceipt('authenticated', 'op-1', OWNER));
    const result = await mountedHook(actions);

    await act(async () => { await result.current.run('login'); });

    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER });
    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.operation.get).toHaveBeenCalled();
  });

  it('relogins through the same GeneratedClient when the home is already authenticated', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValueOnce(statusReceipt({ authenticated: true, owner: OWNER }))
      .mockResolvedValueOnce(statusReceipt({ authenticated: true, owner: OWNER_RENEWED }));
    client.auth.relogin.mockResolvedValue({ ...beginPending('op-2'), operationId: 'op-2' });
    client.auth.operation.get.mockResolvedValue(loginReceipt('authenticated', 'op-2', OWNER_RENEWED));
    const result = await mountedHook(actions);

    await act(async () => { await result.current.run('login'); });

    expect(client.auth.relogin).toHaveBeenCalledTimes(1);
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(result.current.snapshot.account).toMatchObject({ status: 'authenticated', owner: OWNER_RENEWED });
  });

  it('shows the DAEMON_NOT_READY logout refusal as a typed failed result without inventing success', async () => {
    const { client, actions } = chainActions(fakeClient());
    client.onboarding.status
      .mockResolvedValue(statusReceipt({ authenticated: true, owner: OWNER }));
    client.auth.logout.mockRejectedValue(new DomainError(
      'DAEMON_NOT_READY',
      'no logout custody capability is registered for this home and phase',
      {},
      dispatchDiagnostics('auth.logout'),
    ));
    const result = await mountedHook(actions);

    await act(async () => { await result.current.logout(); });

    expect(result.current.logoutState?.status).toBe('failed');
    expect(result.current.logoutState?.code).toBe('DAEMON_NOT_READY');
    expect(result.current.logoutState?.message).toContain('DAEMON_NOT_READY');
  });
});

describe('snapshot projections used by the settings account section', () => {
  it('keeps the snapshot and logout state when logout is refused without dispatch', async () => {
    const getAccountState = vi.fn(async () =>
      ({ account: { status: 'authenticated', owner: OWNER }, device: { status: 'ready' } }) satisfies AccountSnapshot);
    const actions: AccountActions = {
      ...stubAccountActions(),
      getAccountState,
      logoutAccount: async () => ({ status: 'unknown', refusal: { code: 'METHOD_NOT_FOUND', source: 'auth.logout' } }),
    };
    const notify = vi.fn();
    const { result } = renderHook(() => useAccountSettings(actions, notify));
    await act(async () => {});

    await act(async () => { await result.current.logout(); });

    expect(notify).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      tone: 'warning', text: '退出本机登录暂不可用。', source: 'auth.logout · METHOD_NOT_FOUND',
    }));
    expect(result.current.logoutState).toBeNull();
    expect(result.current.snapshot.account.status).toBe('authenticated');
    expect(result.current.canLogout).toBe(true);
  });
});

it.each([
  ['authenticated', 'authenticated'], ['expired', 'failed'], ['denied', 'failed'], ['unknown', 'unknown'],
])('reconciles restored %s login in its controller without a second status read', async (state, expected) => {
  const client = fakeClient();
  client.onboarding.status.mockResolvedValue(pendingLoginStatus);
  client.auth.operation.get.mockResolvedValue({ ok: true, operation: {
    kind: 'login', operationId: 'op-1', state, owner: OWNER, verification: null,
  } });
  const port = createConnectedAccountPort(asClient(client), allowAll);
  const actions = { ...stubAccountActions(), ...port.actions };
  const { result } = renderHook(() => useAccountSettings(actions));
  await waitFor(() => expect(client.auth.operation.get).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(result.current.snapshot.account.status).toBe(expected));
  expect(result.current.snapshot.device.status).toBe('not-ready');
  expect(client.onboarding.status).toHaveBeenCalledTimes(1);
  expect(client.auth.login.begin).not.toHaveBeenCalled();
  expect(client.auth.relogin).not.toHaveBeenCalled();
});

it('follows the restored verification interval until the receipt is confirmed', async () => {
  vi.useFakeTimers();
  try {
    const client = fakeClient();
    client.onboarding.status.mockResolvedValue(pendingLoginStatus);
    client.auth.operation.get.mockResolvedValueOnce(loginReceipt('pending'))
      .mockResolvedValueOnce(loginReceipt('authenticated', 'op-1', OWNER));
    const { actions } = createConnectedAccountPort(asClient(client), allowAll);
    const { result } = renderHook(() => useAccountSettings(actions));
    await act(async () => {});
    await act(async () => { await vi.advanceTimersByTimeAsync(4999); });
    expect(client.auth.operation.get).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(result.current.snapshot.account).toEqual({ status: 'authenticated', owner: OWNER });
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(client.auth.relogin).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});

it.each(['refresh', 'remount'])('keeps the authenticated receipt when %s overlaps reconciliation', async overlap => {
  const client = fakeClient();
  client.onboarding.status.mockResolvedValue(pendingLoginStatus);
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  client.auth.operation.get.mockImplementation(async () => {
    await pending;
    return loginReceipt('authenticated', 'op-1', OWNER);
  });
  const port = createConnectedAccountPort(asClient(client), allowAll);
  const actions = { ...stubAccountActions(), ...port.actions };
  let hook = renderHook(() => useAccountSettings(actions));
  await waitFor(() => expect(client.auth.operation.get).toHaveBeenCalledTimes(1));

  if (overlap === 'refresh') {
    await act(async () => { await hook.result.current.run('read'); });
  } else {
    hook.unmount();
    hook = renderHook(() => useAccountSettings(actions));
  }
  await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(2));
  await act(async () => { release(); await pending; });

  await waitFor(() => expect(hook.result.current.snapshot.account).toEqual({ status: 'authenticated', owner: OWNER }));
  expect(hook.result.current.snapshot.pendingLogin).toBeUndefined();
  expect(hook.result.current.snapshot.device.status).toBe('not-ready');
  expect(client.auth.operation.get).toHaveBeenCalledTimes(1);
  expect(client.auth.login.begin).not.toHaveBeenCalled();
  expect(client.auth.relogin).not.toHaveBeenCalled();
});

it.each(['run', 'retry'] as const)('keeps the verify-previous-attempt answer over a login refusal when %s meets an unreconciled receipt', async entry => {
  const client = fakeClient();
  client.onboarding.status.mockResolvedValue(pendingLoginStatus);
  client.auth.operation.get.mockResolvedValue(loginReceipt('pending'));
  const refusing: MethodAccess = method => method === 'auth.login.begin'
    ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true };
  const port = createConnectedAccountPort(asClient(client), refusing);
  const actions = { ...stubAccountActions(), ...port.actions };
  const notify = vi.fn();
  const { result } = renderHook(() => useAccountSettings(actions, notify));
  await waitFor(() => expect(result.current.snapshot.pendingLogin).toBeDefined());
  await waitFor(() => expect(client.auth.operation.get).toHaveBeenCalled());
  await act(async () => { await (entry === 'run' ? result.current.run('login') : result.current.retry()); });
  expect(notify).not.toHaveBeenCalled();
  expect(client.auth.login.begin).not.toHaveBeenCalled();
});

/*
 * Decision record (#1301 native authorization opener, 2026-12-19): inside the
 * desktop shell the injected `window.mobeNativeShell.openAuthorization` is the
 * only way the login page reaches the system browser. With it, a login opens no
 * WebView popup, opens the authorization URL once per authorization, and the
 * 「打开授权页」 control reopens it; without it the plain-browser blank popup and
 * link fallback stay as they were.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../../src/App';
import { createBackendConnection } from '../../../src/app/backend';
import { createConnectedGuiCapabilities } from '../../../src/app/capabilities';
import { withNativeAuthorization, type AccountActions, type AccountProgress } from '../../../src/features/account';
import { createEmptyState } from '../../../src/state/appReducer';
import { nativeAuthorizationOpener, type AuthOpenResult } from '../../../src/platform/auth';

const URL_A = 'https://auth.example.test/device?user_code=ABCD';
const URL_B = 'https://auth.example.test/device?user_code=EFGH';
const DESCRIPTOR = {
  interfaceVersion: 1, driver: 'contract-mock', phase: 'ready', generation: 'generation-1', catalogDigest: 'sha256:catalog',
} as const;
const METHODS = ['onboarding.status', 'auth.login.begin', 'auth.operation.get', 'auth.operation.cancel']
  .map(name => ({ name, callable: true, state: 'available', mutates: false }) as const);

function device(uri: string, userCode = 'ABCD'): AccountProgress {
  return { event: 'device', verificationUri: uri, userCode, expiresIn: 300, interval: 5 };
}

function innerActions() {
  const listeners = new Set<(progress: AccountProgress) => void>();
  const actions: AccountActions = {
    subscribeAccountProgress: listener => { listeners.add(listener); return () => listeners.delete(listener); },
  };
  return { actions, push: (progress: AccountProgress) => { for (const listener of listeners) listener(progress); }, listeners };
}

function mountConnected(restore = false) {
  const pending = {
    kind: 'login', operationId: 'op-1', state: 'pending', owner: null, receiptId: null,
    verification: { verificationUri: URL_A, userCode: 'ABCD', intervalSeconds: 5, expiresAt: new Date(Date.now() + 300_000).toISOString() },
  };
  const connection = createBackendConnection({
    async invoke<TResult>(method: string): Promise<TResult> {
      switch (method) {
        case 'onboarding.status': return { ok: true, phase: 'serving', authenticated: false, deviceReady: false, initialized: false,
          operations: restore ? [{ kind: 'login', operationId: 'op-1', state: 'pending', receiptId: null }] : [], nextActions: [], owner: null } as TResult;
        case 'auth.login.begin': return { ok: true, ...pending } as TResult;
        case 'auth.operation.get': return (restore ? Promise.resolve({ ok: true, operation: pending }) : new Promise(() => undefined)) as Promise<TResult>;
        default: throw new Error(`unexpected method ${method}`);
      }
    },
  }, { ...DESCRIPTOR, methods: METHODS });
  const capabilities = createConnectedGuiCapabilities(connection);
  render(<App backend={{ status: 'connected', connection }} capabilities={capabilities}
    initialState={createEmptyState('complete')} initialPage="settings" />);
  return capabilities;
}

afterEach(() => {
  vi.restoreAllMocks();
  delete (window as { mobeNativeShell?: unknown }).mobeNativeShell;
});

describe('native authorization opener', () => {
  it('is present only when the shell injects it and never forwards more than the acknowledgement', async () => {
    expect(nativeAuthorizationOpener({})).toBeUndefined();
    expect(nativeAuthorizationOpener({ mobeNativeShell: {} })).toBeUndefined();
    const openAuthorization = vi.fn(async () => ({ ok: true, opened: true, url: URL_A }));
    const open = nativeAuthorizationOpener({ mobeNativeShell: { openAuthorization } })!;
    expect(await open(URL_A)).toEqual({ ok: true, opened: true });
    expect(openAuthorization).toHaveBeenCalledExactlyOnceWith(URL_A);
    const refused = nativeAuthorizationOpener({ mobeNativeShell: { openAuthorization: async () => ({
      ok: false, opened: false, code: 'AUTHORIZATION_URL_REFUSED', retryable: false, detail: URL_A,
    }) } })!;
    expect(await refused(URL_A)).toEqual({ ok: false, opened: false, code: 'AUTHORIZATION_URL_REFUSED', retryable: false });
    const thrown = nativeAuthorizationOpener({ mobeNativeShell: { openAuthorization: async () => { throw new Error(URL_A); } } })!;
    expect(await thrown(URL_A)).toEqual({ ok: false, opened: false });
  });

  it('opens each authorization once, again after a restart, and reports the outcome on progress', async () => {
    const inner = innerActions();
    const answers: AuthOpenResult[] = [{ ok: true, opened: true }, { ok: false, opened: false, code: 'SYSTEM_BROWSER_UNAVAILABLE', retryable: true }];
    const open = vi.fn(async () => answers.shift() ?? { ok: true, opened: true });
    const actions = withNativeAuthorization(inner.actions, open);
    const first: AccountProgress[] = [];
    const second: AccountProgress[] = [];
    const stopFirst = actions.subscribeAccountProgress!(progress => first.push(progress));
    actions.subscribeAccountProgress!(progress => second.push(progress));
    expect(inner.listeners.size).toBe(1);

    await act(async () => { inner.push(device(URL_A)); inner.push(device(URL_A)); inner.push(device(URL_A)); });
    expect(open).toHaveBeenCalledExactlyOnceWith(URL_A);
    expect(first.at(-1)).toMatchObject({ verificationUri: URL_A, openAvailable: true, openOpened: true });
    expect(second.some(progress => progress.openOpened)).toBe(true);

    await act(async () => { inner.push(device(URL_B, 'EFGH')); inner.push(device(URL_B, 'EFGH')); });
    expect(open).toHaveBeenCalledTimes(2);
    expect(open).toHaveBeenLastCalledWith(URL_B);
    expect(first.at(-1)).toMatchObject({ verificationUri: URL_B, openError: 'SYSTEM_BROWSER_UNAVAILABLE' });

    expect(await actions.openAuthorization!()).toEqual({ ok: true, opened: true });
    expect(open).toHaveBeenLastCalledWith(URL_B);
    stopFirst();
    expect(inner.listeners.size).toBe(1);
  });

  it('never opens an unsafe URL and fails closed before any authorization', async () => {
    const inner = innerActions();
    const open = vi.fn(async () => ({ ok: true, opened: true }));
    const actions = withNativeAuthorization(inner.actions, open);
    const seen: AccountProgress[] = [];
    actions.subscribeAccountProgress!(progress => seen.push(progress));
    expect(await actions.openAuthorization!()).toEqual({ ok: false, opened: false, retryable: false });
    await act(async () => { inner.push(device('javascript:alert(1)')); inner.push({ event: 'authenticated' }); });
    expect(open).not.toHaveBeenCalled();
    expect(seen).toHaveLength(2);
  });

  it('a desktop login opens no WebView popup and hands the URL to the shell, also from the button', async () => {
    const popup = vi.spyOn(window, 'open').mockReturnValue(null);
    const openAuthorization = vi.fn(async () => ({ ok: true, opened: true }));
    (window as { mobeNativeShell?: unknown }).mobeNativeShell = { openAuthorization };
    const capabilities = mountConnected();
    expect(capabilities.account.openAuthorization).toBeTypeOf('function');
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: '登录 mobe' }));

    await waitFor(() => expect(openAuthorization).toHaveBeenCalledExactlyOnceWith(URL_A));
    expect(popup).not.toHaveBeenCalled();
    expect(screen.queryByRole('link', { name: '打开授权页' })).toBeNull();
    await user.click(await screen.findByRole('button', { name: '打开授权页' }));
    expect(openAuthorization).toHaveBeenCalledTimes(2);
    expect(popup).not.toHaveBeenCalled();
  });

  it('a login restored after a relaunch opens nothing by itself and its button opens the restored URL', async () => {
    const popup = vi.spyOn(window, 'open').mockReturnValue(null);
    const openAuthorization = vi.fn(async () => ({ ok: true, opened: true }));
    (window as { mobeNativeShell?: unknown }).mobeNativeShell = { openAuthorization };
    mountConnected(true);
    const user = userEvent.setup();

    const button = await screen.findByRole('button', { name: '打开授权页' });
    expect(screen.getByText('授权码：ABCD')).toBeVisible();
    expect(openAuthorization).not.toHaveBeenCalled();
    await user.click(button);

    expect(openAuthorization).toHaveBeenCalledExactlyOnceWith(URL_A);
    expect(screen.queryByText(/无法打开系统浏览器/)).toBeNull();
    expect(popup).not.toHaveBeenCalled();
  });

  it('a plain browser keeps the blank popup and the link fallback', async () => {
    const popup = vi.spyOn(window, 'open').mockReturnValue(null);
    const capabilities = mountConnected();
    expect(capabilities.account.openAuthorization).toBeUndefined();
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: '登录 mobe' }));

    expect(popup).toHaveBeenCalledExactlyOnceWith('about:blank', '_blank');
    expect(await screen.findByRole('link', { name: '打开授权页' })).toHaveAttribute('href', URL_A);
  });
});

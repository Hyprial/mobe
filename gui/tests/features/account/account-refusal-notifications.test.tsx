/*
 * Decision record (unavailable copy to notifications, PR 1f/F5, 2026-11-14):
 * the settings account section keeps its controls when a call is refused by the
 * served catalog. Operating the control raises one `${subject}暂不可用。` warning
 * toast whose notice source is `method · CODE`; the snapshot, busy gate and
 * logout state do not move, and the page writes no explanation.
 * A client without a logout action does not render the logout control.
 * Decision record (GUI rework F, 2026-12-09): the local notification centre is deleted, so the bell
 * that listed each refusal's `来源 · method · CODE` is gone with it. The source is asserted where it can
 * still be read (the notice handed to the port, the reducer); through the shell a case asserts the toast
 * text and that no surface shows the reason. The cases of a history that follows the signed-in session
 * keep their toast half: toasts are dropped when a confirmed identity changes and kept otherwise.
 * Through the shell `expectNoBellAndNoReason` asserts that no bell is drawn while no module supplies a
 * notifications popover and that no surface shows a refusal's reason.
 * Decision record (GUI rework P4 layer D, 2026-12-09): 用户设置 is a list with sub-pages. Signed out, the list
 * opens with the sign-in block (`账号登录`); signed in, the account, 刷新账号状态 and 退出本机登录 are on the
 * 账号与登录 sub-page, and 退出本机登录 asks through the shared logout confirmation (退出登录). The device
 * destination follows the device ports: without a connection there are none and the route lands elsewhere.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../../src/App';
import { type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import type { OnboardingStatusResult } from '../../../src/client/generated/types';
import { createConnectedAccountPort, useAccountSettings } from '../../../src/features/account';
import { type AccountActions, type AccountSnapshot } from '../../../src/features/account';
import { createEmptyState } from '../../../src/state/appReducer';
import { expectUnavailableToast } from '../../support/notify-harness';
import { stubAccountActions } from '../../support/account-actions';

type AccountClient = Pick<GeneratedClient, 'auth' | 'onboarding'>;

function status(overrides: Partial<OnboardingStatusResult> = {}) {
  return {
    ok: true, authenticated: false, deviceReady: true, initialized: true,
    nextActions: [], operations: [], owner: null, phase: 'serving', ...overrides,
  } as unknown as OnboardingStatusResult;
}

function fakeClient(account: OnboardingStatusResult) {
  return {
    onboarding: { status: vi.fn().mockResolvedValue(account) },
    auth: {
      login: { begin: vi.fn() },
      operation: { get: vi.fn(), cancel: vi.fn() },
      relogin: vi.fn(),
      logout: vi.fn(),
    },
  };
}

function refusing(...methods: string[]): MethodAccess {
  return method => methods.includes(method)
    ? { available: false, code: 'METHOD_NOT_FOUND', reason: `${method} 当前后端目录未声明。` }
    : { available: true };
}

function actionsOf(client: ReturnType<typeof fakeClient>, access: MethodAccess): AccountActions {
  const port = createConnectedAccountPort(client as unknown as AccountClient, access);
  return { ...stubAccountActions(), ...port.actions };
}

function Shell({ actions }: { readonly actions: AccountActions }) {
  return <App capabilities={{ account: actions }}
    initialState={createEmptyState('complete')} initialPage="settings" />;
}

async function openAccount(user: ReturnType<typeof userEvent.setup>, owner = 'owner@example.invalid') {
  await user.click(await screen.findByRole('button', { name: '账号与登录' }));
  expect(await screen.findByText(`${owner}（本机账号）`)).toBeInTheDocument();
}

function expectNoBellAndNoReason(): void {
  expect(screen.queryByRole('button', { name: /^通知/ })).toBeNull();
  expect(document.body.textContent ?? '').not.toMatch(/METHOD_NOT_FOUND|来源 ·/);
}

describe('refused account calls notify on use', () => {
  it('keeps login enabled and notifies when auth.login.begin is refused', async () => {
    const client = fakeClient(status());
    const user = userEvent.setup();
    render(<Shell actions={actionsOf(client, refusing('auth.login.begin'))} />);
    const login = await screen.findByRole('button', { name: '登录 mobe' });
    expect(login).toBeEnabled();
    expect(screen.getByRole('button', { name: '刷新账号状态' })).toBeEnabled();

    await user.click(login);

    expectUnavailableToast('登录暂不可用。');
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '登录 mobe' })).toBeEnabled();
    expect(screen.getByText('未登录')).toBeInTheDocument();
    expect(document.querySelector('.user-settings__sign-in')!.textContent).not.toMatch(/暂不可用|不可用/);
    expectNoBellAndNoReason();
  });

  it('notifies for a refused status refresh and keeps the displayed account', async () => {
    const client = fakeClient(status({ authenticated: true, owner: 'owner@example.invalid' } as never));
    let refused = false;
    const access: MethodAccess = method => refused && method === 'onboarding.status'
      ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true };
    const user = userEvent.setup();
    render(<Shell actions={actionsOf(client, access)} />);
    await openAccount(user);
    refused = true;

    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));

    expectUnavailableToast('刷新账号状态暂不可用。');
    expect(screen.getByText('owner@example.invalid（本机账号）')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '刷新账号状态' })).toBeEnabled();
    expect(client.onboarding.status).toHaveBeenCalledTimes(1);
  });

  it('keeps logout enabled when auth.logout is refused and leaves the state untouched', async () => {
    const client = fakeClient(status({ authenticated: true, owner: 'owner@example.invalid' } as never));
    const user = userEvent.setup();
    render(<Shell actions={actionsOf(client, refusing('auth.logout'))} />);
    await openAccount(user);
    const logout = screen.getByRole('button', { name: '退出本机登录' });
    expect(logout).toBeEnabled();
    expect(screen.queryByText(/暂不支持/)).not.toBeInTheDocument();

    await user.click(logout);
    await user.click(await screen.findByRole('button', { name: '退出登录' }));

    expectUnavailableToast('退出本机登录暂不可用。');
    expect(client.auth.logout).not.toHaveBeenCalled();
    expect(screen.getByText('owner@example.invalid（本机账号）')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '退出本机登录' })).toBeEnabled();
    expect(screen.queryByText('账号退出')).not.toBeInTheDocument();
    expectNoBellAndNoReason();
  });

  it('does not render the logout control for a client without a logout action', async () => {
    const client = fakeClient(status({ authenticated: true, owner: 'owner@example.invalid' } as never));
    const { logoutAccount: _logout, ...withoutLogout } = actionsOf(client, refusing());
    render(<Shell actions={withoutLogout} />);
    await openAccount(userEvent.setup());
    expect(screen.queryByRole('button', { name: '退出本机登录' })).not.toBeInTheDocument();
    expect(screen.queryByText(/暂不支持|不支持退出/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '刷新账号状态' })).toBeEnabled();
  });
});

function fakePopup() {
  return { closed: false, opener: {}, close: vi.fn(), location: { href: 'about:blank', replace: vi.fn() } };
}

describe('restoring a device login in Settings', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  function pendingClient(uri = 'https://auth.example/device', remaining = 300) {
    const login = { kind: 'login', operationId: 'restored', state: 'pending', receiptId: null } as const;
    const client = fakeClient(status({ operations: [login] }));
    client.auth.operation.get.mockResolvedValue({ ok: true, operation: {
      ...login, verification: {
        verificationUri: uri, userCode: 'ABCD', intervalSeconds: 5,
        expiresAt: new Date(Date.now() + remaining * 1000).toISOString(),
      },
    } });
    return client;
  }

  it('restores a manual link, code and cancel action without a popup or another login', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const client = pendingClient();
    const user = userEvent.setup();
    render(<Shell actions={actionsOf(client, refusing())} />);
    const link = await screen.findByRole('link', { name: '打开授权页' });
    expect(link).toHaveAttribute('href', 'https://auth.example/device');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText('授权码：ABCD')).toBeVisible();
    expect(screen.getByText(/切换账号.*取消授权.*重新登录.*新链接/)).toBeVisible();
    expect(screen.getByText(/授权剩余约 [45] 分/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expect(await screen.findByRole('link', { name: '打开授权页' })).toBeVisible();
    client.auth.operation.cancel.mockResolvedValue({ ok: true, cancelled: true });
    client.auth.operation.get.mockResolvedValue({ operation: { kind: 'login', operationId: 'restored', state: 'cancelled' } });
    client.onboarding.status.mockResolvedValue(status());
    await user.click(screen.getByRole('button', { name: '取消授权' }));
    expect(client.auth.operation.cancel).toHaveBeenCalledExactlyOnceWith({ operationId: 'restored' });
    expect(await screen.findByRole('button', { name: '登录 mobe' })).toBeEnabled();
    expect(screen.queryByRole('link', { name: '打开授权页' })).toBeNull();
    expect(open).not.toHaveBeenCalled();
    expect(client.auth.login.begin).not.toHaveBeenCalled();
  });

  it.each([['javascript:alert(1)', 300], ['https://auth.example/device', -1]] as const)(
    'offers recovery instead of an unsafe or expired URL (%s, %s)', async (uri, remaining) => {
      const client = pendingClient(uri, remaining);
      render(<Shell actions={actionsOf(client, refusing())} />);
      expect(await screen.findByRole('button', { name: '取消授权' })).toBeEnabled();
      expect(screen.getByText('请刷新账号状态。如果仍未显示授权链接，请取消授权后重新登录。')).toBeVisible();
      expect(screen.queryByRole('link', { name: '打开授权页' })).toBeNull();
      expect(screen.queryByText('授权码：ABCD')).toBeNull();
      expect(client.auth.login.begin).not.toHaveBeenCalled();
    },
  );
});

describe('a refused login starts nothing', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('opens no window, keeps the button enabled and not busy, and notifies', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => fakePopup() as unknown as Window);
    const client = fakeClient(status());
    const user = userEvent.setup();
    render(<Shell actions={actionsOf(client, refusing('auth.login.begin'))} />);
    const login = await screen.findByRole('button', { name: '登录 mobe' });

    await user.click(login);

    expectUnavailableToast('登录暂不可用。');
    expect(open).not.toHaveBeenCalled();
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '登录 mobe' })).toBeEnabled();
    expect(screen.queryByText('正在等待授权完成，请在授权页继续。')).not.toBeInTheDocument();
  });

  it('refuses before the window when only the receipt read is refused', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => fakePopup() as unknown as Window);
    const client = fakeClient(status());
    const user = userEvent.setup();
    render(<Shell actions={actionsOf(client, refusing('auth.operation.get'))} />);
    await user.click(await screen.findByRole('button', { name: '登录 mobe' }));
    expectUnavailableToast('登录暂不可用。');
    expect(open).not.toHaveBeenCalled();
    expectNoBellAndNoReason();
  });

  it('still opens the window inside the click call stack when login is allowed', async () => {
    const popup = fakePopup();
    const open = vi.spyOn(window, 'open').mockImplementation(() => popup as unknown as Window);
    const client = fakeClient(status());
    client.auth.login.begin.mockReturnValue(new Promise(() => undefined));
    render(<Shell actions={actionsOf(client, refusing())} />);
    const login = await screen.findByRole('button', { name: '登录 mobe' });

    fireEvent.click(login);

    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith('about:blank', '_blank');
    expect(popup.close).not.toHaveBeenCalled();
  });

  it('refuses retry() and run(login) before any window, cancellation or busy state', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => fakePopup() as unknown as Window);
    const client = fakeClient(status());
    const notify = vi.fn();
    const actions = actionsOf(client, refusing('auth.login.begin'));
    const { result } = renderHook(() => useAccountSettings(actions, notify));
    await waitFor(() => expect(result.current.busy).toBeNull());
    await act(async () => { await result.current.retry(); });
    await act(async () => { await result.current.run('login'); });
    expect(open).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledTimes(2);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({
      text: '登录暂不可用。', source: 'auth.login.begin · METHOD_NOT_FOUND',
    }));
    expect(result.current.busy).toBeNull();
  });
});

describe('a refused cancellation leaves the running login alone', () => {
  afterEach(() => { vi.restoreAllMocks(); });

  it('notifies once, closes no window and lets the login finish', async () => {
    const popup = fakePopup();
    vi.spyOn(window, 'open').mockImplementation(() => popup as unknown as Window);
    const client = fakeClient(status());
    let release: (value: { operationId: string }) => void = () => undefined;
    client.auth.login.begin.mockReturnValue(new Promise(resolve => { release = resolve; }));
    client.auth.operation.get.mockResolvedValue({ operation: {
      kind: 'login', operationId: 'op-1', state: 'authenticated', owner: 'owner@example.invalid',
    } });
    client.onboarding.status
      .mockResolvedValueOnce(status())
      .mockResolvedValue(status({ authenticated: true, owner: 'owner@example.invalid' } as never));
    const notify = vi.fn();
    const actions = actionsOf(client, refusing('auth.operation.cancel'));
    const { result } = renderHook(() => useAccountSettings(actions, notify));
    await waitFor(() => expect(result.current.busy).toBeNull());
    let login: Promise<void> = Promise.resolve();
    act(() => { login = result.current.run('login'); });
    await waitFor(() => expect(result.current.busy).toBe('login'));

    await act(async () => { await result.current.cancel(); });

    expect(notify).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      text: '取消授权暂不可用。', source: 'auth.operation.cancel · METHOD_NOT_FOUND',
    }));
    expect(popup.close).not.toHaveBeenCalled();
    expect(result.current.busy).toBe('login');
    await act(async () => { release({ operationId: 'op-1' }); await login; });
    expect(result.current.snapshot.account.status).toBe('authenticated');
    expect(result.current.busy).toBeNull();
  });
});

function scripted() {
  let authenticated = true;
  let refuseStatus = false;
  let failStatus = false;
  let owner = 'owner@example.invalid';
  const signedIn = (): AccountSnapshot => ({ account: { status: 'authenticated', owner }, device: { status: 'ready' } });
  const actions: AccountActions = {
    ...stubAccountActions(),
    getAccountState: async () => failStatus ? Promise.reject(new Error('boom')) : refuseStatus
      ? { account: { status: 'unavailable', refusal: { code: 'METHOD_NOT_FOUND', source: 'onboarding.status' } }, device: { status: 'unknown', message: 'x' } }
      : authenticated ? signedIn() : { account: { status: 'unauthenticated' }, device: { status: 'not-ready' } },
    logoutAccount: async () => {
      authenticated = false;
      return { status: 'logged-out', snapshot: { account: { status: 'unauthenticated' }, device: { status: 'not-ready' } } };
    },
    authenticateAccount: async () => ({ status: 'unauthenticated' }),
    loginRefusal: () => ({ code: 'METHOD_NOT_FOUND', source: 'auth.login.begin' }),
  };
  return {
    actions,
    refuse: (value: boolean) => { refuseStatus = value; },
    fail: (value: boolean) => { failStatus = value; },
    relogin: (next: string) => { owner = next; },
    signOut: () => { authenticated = false; },
  };
}


describe('toasts follow the signed-in session', () => {
  async function raised() {
    const harness = scripted();
    const user = userEvent.setup();
    render(<Shell actions={harness.actions} />);
    await openAccount(user);
    harness.refuse(true);
    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expectUnavailableToast('刷新账号状态暂不可用。');
    harness.refuse(false);
    return { harness, user };
  }

  it('keeps the toast when a dispatched status read fails', async () => {
    const { harness, user } = await raised();
    harness.fail(true);
    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expect(await screen.findByText('账号服务不可用，请检查本机服务后刷新状态。')).toBeInTheDocument();
    expectUnavailableToast('刷新账号状态暂不可用。');
  });

  it('drops the toast when the status is confirmed unauthenticated, as logout does', async () => {
    const { harness, user } = await raised();
    harness.signOut();
    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    await screen.findByRole('button', { name: '登录 mobe' });
    expect(document.querySelector('.toast-host')).toBeNull();
  });

  it('drops the toast when another owner is confirmed without a signed-out state', async () => {
    const { harness, user } = await raised();
    harness.relogin('other@example.invalid');
    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expect(await screen.findByText('other@example.invalid（本机账号）')).toBeInTheDocument();
    expect(document.querySelector('.toast-host')).toBeNull();
  });

  it('keeps the toast when the same owner is confirmed again', async () => {
    const { user } = await raised();
    await user.click(screen.getByRole('button', { name: '刷新账号状态' }));
    expect(await screen.findByText('owner@example.invalid（本机账号）')).toBeInTheDocument();
    expectUnavailableToast('刷新账号状态暂不可用。');
  });
});

describe('the device destination without any content', () => {
  it('redirects its route when status is refused and no device port exists', async () => {
    const client = fakeClient(status());
    render(<App capabilities={{ account: actionsOf(client, refusing('onboarding.status')) }}
      initialState={createEmptyState('complete')} initialPage="device" />);
    await screen.findByRole('button', { name: '我的账号' });
    await waitFor(() => expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).not.toBe('device'));
  });
});

describe('the status read the page starts by itself', () => {
  it('renders no status field and raises no notification when onboarding.status is refused before dispatch', async () => {
    const client = fakeClient(status());
    render(<Shell actions={actionsOf(client, refusing('onboarding.status'))} />);
    const login = await screen.findByRole('button', { name: '登录 mobe' });
    const card = document.querySelector('.user-settings__sign-in')!;
    expect(client.onboarding.status).not.toHaveBeenCalled();
    expect(card.querySelector('[role="status"]')).toBeNull();
    expect(card.querySelector('.state-error, [role="alert"]')).toBeNull();
    expect(card.textContent).not.toMatch(/账号状态不可用|未登录|暂时无法读取/);
    expect(login).toBeEnabled();
    expect(document.querySelector('.toast-host .toast')).toBeNull();
  });

  it('keeps the failed state for a read that was dispatched and failed', async () => {
    const client = fakeClient(status());
    client.onboarding.status.mockRejectedValue(new Error('boom'));
    render(<Shell actions={actionsOf(client, refusing())} />);
    expect(await screen.findByText('暂时无法读取账号信息，请刷新重试。')).toBeInTheDocument();
    expect(client.onboarding.status).toHaveBeenCalledTimes(1);
    expect(document.querySelector('.toast-host .toast')).toBeNull();
  });
});

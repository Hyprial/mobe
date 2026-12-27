/**
 * #2671: an unfinished renewal preserves the signed-in account. A successful
 * receipt triggers one status read, and a failed receipt restores ordinary
 * expiry. Settings offers cancellation and the organization notice leads to
 * settings without starting another authorization. An unconfirmed cancellation
 * resumes receipt polling, and the next sign-in uses the existing home status.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useReducer, useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppShell } from '../../../src/app/AppShell';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry } from '../../../src/app/routes';
import { deviceModule } from '../../../src/app/routes/device';
import { orgModule } from '../../../src/app/routes/org';
import { DomainError, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import type { AuthOperationGetResult, OnboardingStatusResult } from '../../../src/client/generated/types';
import {
  AccountSessionProvider,
  LoginExpiredNotice,
  UserSettingsView,
  createConnectedAccountPort,
  useAccountSettings,
  useUserSettingsController,
  type AccountActions,
  type ThemeChoice,
} from '../../../src/features/account';
import { createOrgLiveSource } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { renderWithNotifications } from '../../support/notify-harness';
import { orgBackendFor } from '../../support/org-backend';
import { notServed, orgList, orgPortDouble } from '../../support/org/shell-harness';

type AccountClient = Pick<GeneratedClient, 'auth' | 'onboarding'>;
type StatusOperation = OnboardingStatusResult['operations'][number];
type LoginReceipt = Extract<AuthOperationGetResult['operation'], { kind: 'login' | 'register' }>;

const allowAll: MethodAccess = () => ({ available: true });
const OWNER = 'owner@example.invalid';
const USERNAME = 'renewing-user';
const OPERATION_ID = 'op-renewal';
const EXPIRED_TITLE = '登录已失效，请重新登录';
const EXPIRED_DETAIL = '账号仍保持登录状态，重新登录以恢复组织加入与登记等操作';
const PENDING_TITLE = '上一次登录还没有完成';
const PENDING_DETAIL = '请在浏览器完成授权，或取消后重新登录。';

const signedIn = { status: 'authenticated', owner: OWNER, username: USERNAME } as const;
const signedInExpired = { ...signedIn, loginExpired: true } as const;

function statusPayload(extra: Partial<OnboardingStatusResult> = {}): OnboardingStatusResult {
  return {
    ok: true,
    authenticated: true,
    deviceReady: true,
    initialized: true,
    nextActions: [],
    operations: [],
    owner: OWNER,
    username: USERNAME,
    phase: 'serving',
    ...extra,
  };
}

function loginOperation(state: StatusOperation['state']): StatusOperation {
  return { kind: 'login', operationId: OPERATION_ID, receiptId: null, state };
}

function unfinishedStatus(state: 'pending' | 'unknown' = 'pending'): OnboardingStatusResult {
  return statusPayload({ loginExpired: true, operations: [loginOperation(state)] });
}

function fakeAccountClient(initial = unfinishedStatus()) {
  return {
    onboarding: {
      device: { ensure: vi.fn<AccountClient['onboarding']['device']['ensure']>() },
      initialize: vi.fn<AccountClient['onboarding']['initialize']>(),
      status: vi.fn<AccountClient['onboarding']['status']>().mockResolvedValue(initial),
    },
    auth: {
      login: { begin: vi.fn<AccountClient['auth']['login']['begin']>() },
      operation: {
        get: vi.fn<AccountClient['auth']['operation']['get']>().mockResolvedValue(operationReceipt('pending')),
        cancel: vi.fn<AccountClient['auth']['operation']['cancel']>(),
      },
      relogin: vi.fn<AccountClient['auth']['relogin']>(),
      logout: vi.fn<AccountClient['auth']['logout']>(),
    },
  } satisfies AccountClient;
}

function verificationPayload() {
  return {
    verificationUri: 'https://auth.example.invalid/device',
    userCode: 'ABCD-1234',
    expiresAt: new Date(Date.now() + 300_000).toISOString(),
    intervalSeconds: 5,
  };
}

function operationReceipt(
  state: LoginReceipt['state'],
  verification: LoginReceipt['verification'] = null,
  completion?: LoginReceipt['completion'],
): AuthOperationGetResult {
  return {
    ok: true,
    operation: {
      kind: 'login',
      operationId: OPERATION_ID,
      owner: state === 'authenticated' ? OWNER : null,
      receiptId: state === 'authenticated' ? 'receipt-renewal' : null,
      state,
      verification,
      ...(completion ? { completion } : {}),
    },
  };
}

function SettingsProbe({ accountActions }: { readonly accountActions: AccountActions }) {
  const [theme, setTheme] = useState<ThemeChoice>('system');
  const { model, actions } = useUserSettingsController({
    section: undefined,
    accountActions,
    connected: true,
    profile: undefined,
    theme,
    onChooseTheme: setTheme,
    deviceName: null,
    onOpenSection: () => undefined,
  });
  return <UserSettingsView model={model} actions={actions} />;
}

async function cancelRestoredRenewalWithoutConfirmation(client: ReturnType<typeof fakeAccountClient>) {
  const verification = { ...verificationPayload(), intervalSeconds: 7 };
  const intervalMs = verification.intervalSeconds * 1000;
  client.auth.operation.get.mockResolvedValue(operationReceipt('pending', verification));
  let rejectCancel!: (error: Error) => void;
  client.auth.operation.cancel.mockReturnValueOnce(new Promise((_, reject) => { rejectCancel = reject; }));
  const { actions } = createConnectedAccountPort(client, allowAll);
  renderWithNotifications(<SettingsProbe accountActions={actions} />);

  await act(async () => {});
  const signIn = within(screen.getByRole('region', { name: '账号登录' }));
  expect(signIn.getByText(PENDING_TITLE)).toBeInTheDocument();
  expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });

  await act(async () => { fireEvent.click(signIn.getByRole('button', { name: '取消授权' })); });
  expect(client.auth.operation.cancel).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
  expect(signIn.queryByText(PENDING_TITLE)).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(intervalMs); });
  expect(client.auth.operation.get).toHaveBeenCalledTimes(1);

  await act(async () => { rejectCancel(new Error('取消授权回执未收到')); });
  expect(client.onboarding.status).toHaveBeenCalledTimes(2);
  return { signIn, intervalMs };
}

function holdNextLoginReceipt(client: ReturnType<typeof fakeAccountClient>) {
  const begin = {
    ok: true, operationId: 'op-next-login', intent: 'login', owner: null,
    state: 'pending', verification: null,
  } as const;
  client.auth.relogin.mockResolvedValue(begin);
  client.auth.login.begin.mockResolvedValue(begin);
  client.auth.operation.get.mockReturnValueOnce(new Promise(() => undefined));
  vi.spyOn(window, 'open').mockReturnValue(null);
}

function mountOrgShell(accountActions: AccountActions) {
  const port = orgPortDouble((method) => {
    if (method === 'org.list') return orgList([{ org: 'group-alpha', role: 'owner', current: true }]);
    if (method === 'targets') return { targets: [] };
    return notServed(method);
  });
  const capabilities: GuiCapabilities = {
    account: accountActions,
    orgSource: createOrgLiveSource(orgBackendFor(port), allowAll),
  };
  const registry = createRouteRegistry([deviceModule, orgModule]);

  function Harness() {
    const [state, dispatch] = useReducer(appReducer, undefined, () =>
      appReducer(createEmptyState(), { type: 'navigate', page: 'org' }),
    );
    return <AppShell state={state} dispatch={dispatch} registry={registry} />;
  }

  return render(
    <GuiCapabilitiesProvider value={capabilities}>
      <Harness />
    </GuiCapabilitiesProvider>,
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('projectAccountStatus · unfinished renewal', () => {
  it.each(['pending', 'unknown'] as const)('keeps a %s renewal alongside the expired account', async (state) => {
    const client = fakeAccountClient(unfinishedStatus(state));
    const { actions } = createConnectedAccountPort(client, allowAll);

    const snapshot = await actions.getAccountState!();

    expect(snapshot.account).toEqual(signedInExpired);
    expect(snapshot.pendingLogin).toEqual({ operationId: OPERATION_ID });
  });

  it('omits pendingLogin for an authenticated account without loginExpired', async () => {
    const client = fakeAccountClient(statusPayload({ operations: [loginOperation('pending')] }));
    const { actions } = createConnectedAccountPort(client, allowAll);

    const snapshot = await actions.getAccountState!();

    expect(snapshot.account).toEqual(signedIn);
    expect(snapshot).not.toHaveProperty('pendingLogin');
  });
});

describe('用户设置与组织页 · unfinished renewal', () => {
  it('shows the unfinished renewal and offers cancellation in settings', async () => {
    const client = fakeAccountClient();
    const { actions } = createConnectedAccountPort(client, allowAll);
    renderWithNotifications(<SettingsProbe accountActions={actions} />);

    const signIn = within(await screen.findByRole('region', { name: '账号登录' }));
    expect(await signIn.findByText(PENDING_TITLE)).toBeInTheDocument();
    expect(signIn.getByText(PENDING_DETAIL)).toBeInTheDocument();
    expect(signIn.queryByText(/收发消息不受影响/)).toBeNull();
    expect(signIn.queryByRole('button', { name: '登录 mobe' })).toBeNull();
    expect(signIn.getByRole('button', { name: '取消授权' })).toBeEnabled();
  });

  it('returns to ordinary expiry after cancelling the restored operation', async () => {
    const client = fakeAccountClient();
    client.auth.operation.cancel.mockImplementation(async () => {
      client.auth.operation.get.mockResolvedValue(operationReceipt('cancelled'));
      client.onboarding.status.mockResolvedValue(statusPayload({
        loginExpired: true, operations: [loginOperation('cancelled')],
      }));
      return { ok: true, cancelled: true, operationId: OPERATION_ID, reason: 'cancelled', state: 'cancelled' };
    });
    const { actions } = createConnectedAccountPort(client, allowAll);
    renderWithNotifications(<SettingsProbe accountActions={actions} />);

    const signIn = within(await screen.findByRole('region', { name: '账号登录' }));
    await userEvent.setup().click(await signIn.findByRole('button', { name: '取消授权' }));

    expect(client.auth.operation.cancel).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
    expect(await signIn.findByText(EXPIRED_TITLE)).toBeInTheDocument();
    expect(signIn.getByText(EXPIRED_DETAIL)).toBeInTheDocument();
    expect(signIn.queryByText(/收发消息不受影响/)).toBeNull();
    expect(signIn.getByRole('button', { name: '登录 mobe' })).toBeEnabled();
    expect(signIn.queryByRole('button', { name: '取消授权' })).toBeNull();
    expect(client.auth.relogin).not.toHaveBeenCalled();
  });

  it('opens settings from the organization notice without sending a login or opening a window', async () => {
    const client = fakeAccountClient();
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { actions } = createConnectedAccountPort(client, allowAll);
    mountOrgShell(actions);

    const action = await screen.findByRole('button', { name: '查看登录' });
    expect(screen.getByText(PENDING_TITLE)).toBeInTheDocument();
    expect(screen.getByText(PENDING_DETAIL)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '登录' })).toBeNull();
    await userEvent.setup().click(action);

    expect(await screen.findByRole('heading', { name: '用户设置' })).toBeInTheDocument();
    expect(open).not.toHaveBeenCalled();
    expect(client.auth.relogin).not.toHaveBeenCalled();
    expect(client.auth.login.begin).not.toHaveBeenCalled();
  });
});

describe('用户设置 · resuming sign-in after a restored operation', () => {
  it('restores pending controls and resumes polling when cancellation is unconfirmed', async () => {
    vi.useFakeTimers();
    try {
      const client = fakeAccountClient();
      const { signIn, intervalMs } = await cancelRestoredRenewalWithoutConfirmation(client);

      expect(signIn.getByText(PENDING_TITLE)).toBeInTheDocument();
      expect(signIn.getByText(PENDING_DETAIL)).toBeInTheDocument();
      expect(signIn.getByRole('button', { name: '取消授权' })).toBeEnabled();
      expect(signIn.queryByRole('button', { name: '登录 mobe' })).toBeNull();
      expect(client.auth.operation.get).toHaveBeenCalledTimes(2);
      expect(client.auth.operation.get).toHaveBeenLastCalledWith({ operationId: OPERATION_ID });

      await act(async () => { await vi.advanceTimersByTimeAsync(intervalMs - 1); });
      expect(client.auth.operation.get).toHaveBeenCalledTimes(2);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(client.auth.operation.get).toHaveBeenCalledTimes(3);
      expect(client.auth.operation.get).toHaveBeenLastCalledWith({ operationId: OPERATION_ID });
    } finally {
      vi.useRealTimers();
    }
  });

  it('lets 登录 mobe start one renewal after polling discovers failure following unconfirmed cancellation', async () => {
    vi.useFakeTimers();
    try {
      const client = fakeAccountClient();
      const { signIn, intervalMs } = await cancelRestoredRenewalWithoutConfirmation(client);
      expect(signIn.getByText(PENDING_TITLE)).toBeInTheDocument();
      expect(client.auth.operation.get).toHaveBeenCalledTimes(2);
      client.auth.operation.get.mockResolvedValueOnce(operationReceipt('failed'));

      await act(async () => { await vi.advanceTimersByTimeAsync(intervalMs); });
      expect(client.auth.operation.get).toHaveBeenCalledTimes(3);
      expect(client.onboarding.status).toHaveBeenCalledTimes(2);
      expect(signIn.getByText(EXPIRED_TITLE)).toBeInTheDocument();
      expect(signIn.getByText(EXPIRED_DETAIL)).toBeInTheDocument();
      expect(signIn.queryByText(PENDING_TITLE)).toBeNull();
      expect(signIn.queryByRole('button', { name: '取消授权' })).toBeNull();
      expect(client.auth.relogin).not.toHaveBeenCalled();
      holdNextLoginReceipt(client);
      const login = signIn.getByRole('button', { name: '登录 mobe' });
      expect(login).toBeEnabled();
      await act(async () => { fireEvent.click(login); });

      expect(client.auth.relogin).toHaveBeenCalledTimes(1);
      expect(client.auth.login.begin).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each(['denied', 'expired', 'cancelled'] as const)('uses relogin after a restored renewal ends as %s', async (ending) => {
    const client = fakeAccountClient();
    client.auth.operation.get.mockResolvedValueOnce(operationReceipt(ending));
    const { actions } = createConnectedAccountPort(client, allowAll);
    renderWithNotifications(<SettingsProbe accountActions={actions} />);

    const signIn = within(await screen.findByRole('region', { name: '账号登录' }));
    expect(await signIn.findByText(EXPIRED_TITLE)).toBeInTheDocument();
    expect(signIn.queryByText(PENDING_TITLE)).toBeNull();
    expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
    expect(client.onboarding.status).toHaveBeenCalledTimes(1);
    expect(client.auth.relogin).not.toHaveBeenCalled();
    holdNextLoginReceipt(client);
    await userEvent.setup().click(signIn.getByRole('button', { name: '登录 mobe' }));

    expect(client.auth.relogin).toHaveBeenCalledTimes(1);
    expect(client.auth.login.begin).not.toHaveBeenCalled();
  });

  it('uses login.begin after a restored login fails on a signed-out home', async () => {
    const client = fakeAccountClient(statusPayload({
      authenticated: false, deviceReady: false, initialized: false, owner: null, username: null,
      nextActions: ['login'], operations: [loginOperation('pending')], phase: 'bootstrap',
    }));
    client.auth.operation.get.mockResolvedValueOnce(operationReceipt('failed'));
    const { actions } = createConnectedAccountPort(client, allowAll);
    renderWithNotifications(<SettingsProbe accountActions={actions} />);

    const signIn = within(await screen.findByRole('region', { name: '账号登录' }));
    expect(await signIn.findByText(/本次授权已结束，尚未登录/)).toBeInTheDocument();
    expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    holdNextLoginReceipt(client);
    await userEvent.setup().click(signIn.getByRole('button', { name: '登录 mobe' }));

    expect(client.auth.login.begin).toHaveBeenCalledTimes(1);
    expect(client.auth.relogin).not.toHaveBeenCalled();
  });
});

describe('useAccountSettings · polling an unfinished renewal', () => {
  it('shares one poller between settings and the expiry notice', async () => {
    vi.useFakeTimers();
    try {
      const client = fakeAccountClient();
      const verification = verificationPayload();
      client.auth.operation.get.mockResolvedValue(operationReceipt('pending', verification));
      const { actions: connectedActions } = createConnectedAccountPort(client, allowAll);
      const readLoginOperation = vi.fn(connectedActions.readLoginOperation!);
      const actions = { ...connectedActions, readLoginOperation };
      renderWithNotifications(
        <AccountSessionProvider actions={actions}>
          <SettingsProbe accountActions={actions} />
          <LoginExpiredNotice accountActions={actions} onOpenSettings={vi.fn()} />
        </AccountSessionProvider>,
      );

      await act(async () => {});
      expect(screen.getAllByText(PENDING_TITLE)).toHaveLength(2);
      expect(screen.getByRole('button', { name: '取消授权' })).toBeEnabled();
      expect(screen.getByRole('button', { name: '查看登录' })).toBeEnabled();
      expect(client.onboarding.status).toHaveBeenCalledTimes(1);
      expect(readLoginOperation).toHaveBeenCalledExactlyOnceWith(OPERATION_ID);
      expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });

      await act(async () => { await vi.advanceTimersByTimeAsync(verification.intervalSeconds * 1000); });
      expect(readLoginOperation.mock.calls).toEqual([[OPERATION_ID], [OPERATION_ID]]);
      expect(client.auth.operation.get).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('reads status once after an authenticated receipt and preserves the account meanwhile', async () => {
    vi.useFakeTimers();
    try {
      const client = fakeAccountClient();
      client.auth.operation.get
        .mockResolvedValueOnce(operationReceipt('pending', verificationPayload()))
        .mockResolvedValueOnce(operationReceipt('authenticated'));
      let finishStatusRead!: (status: OnboardingStatusResult) => void;
      const refreshed = new Promise<OnboardingStatusResult>((resolve) => { finishStatusRead = resolve; });
      client.onboarding.status.mockResolvedValueOnce(unfinishedStatus()).mockReturnValueOnce(refreshed);
      const { actions } = createConnectedAccountPort(client, allowAll);
      const { result } = renderHook(() => useAccountSettings(actions));

      await act(async () => {});
      expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
      expect(result.current.snapshot.account).toEqual(signedInExpired);
      expect(result.current.snapshot.pendingLogin).toEqual({ operationId: OPERATION_ID });
      expect(client.onboarding.status).toHaveBeenCalledTimes(1);

      await act(async () => { await vi.advanceTimersByTimeAsync(4_999); });
      expect(client.auth.operation.get).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(client.auth.operation.get.mock.calls).toEqual([[{ operationId: OPERATION_ID }], [{ operationId: OPERATION_ID }]]);
      expect(client.onboarding.status).toHaveBeenCalledTimes(2);
      expect(result.current.snapshot.account).toEqual(signedInExpired);

      await act(async () => { finishStatusRead(statusPayload()); });
      expect(result.current.snapshot.account).toEqual(signedIn);
      expect(result.current.snapshot.pendingLogin).toBeUndefined();
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(client.onboarding.status).toHaveBeenCalledTimes(2);
      expect(client.auth.operation.get).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('returns to ordinary expiry after a failed receipt without another status read', async () => {
    const client = fakeAccountClient();
    let finishPoll!: (receipt: AuthOperationGetResult) => void;
    client.auth.operation.get.mockReturnValueOnce(
      new Promise((resolve) => { finishPoll = resolve; }),
    );
    const { actions } = createConnectedAccountPort(client, allowAll);
    const { result } = renderHook(() => useAccountSettings(actions));

    await waitFor(() => expect(client.auth.operation.get).toHaveBeenCalledTimes(1));
    expect(result.current.snapshot.account).toEqual(signedInExpired);
    expect(result.current.snapshot.pendingLogin).toEqual({ operationId: OPERATION_ID });
    const device = result.current.snapshot.device;

    await act(async () => { finishPoll(operationReceipt('failed')); });

    expect(result.current.snapshot.account).toEqual(signedInExpired);
    expect(result.current.snapshot.device).toEqual(device);
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
    expect(result.current.snapshot.endedLogins).toEqual([{ operationId: OPERATION_ID, ending: 'failed' }]);
    expect(client.onboarding.status).toHaveBeenCalledTimes(1);
  });

  it('discards the successful poll status read when a newer manual read has settled', async () => {
    const client = fakeAccountClient();
    client.auth.operation.get.mockResolvedValue(operationReceipt('authenticated'));
    let finishStatusRead!: (status: OnboardingStatusResult) => void;
    const delayed = new Promise<OnboardingStatusResult>((resolve) => { finishStatusRead = resolve; });
    client.onboarding.status.mockResolvedValueOnce(unfinishedStatus())
      .mockReturnValueOnce(delayed).mockResolvedValueOnce(statusPayload());
    const { actions } = createConnectedAccountPort(client, allowAll);
    const { result } = renderHook(() => useAccountSettings(actions));

    await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(2));
    await act(async () => { await result.current.run('read'); });
    expect(client.onboarding.status).toHaveBeenCalledTimes(3);
    expect(result.current.snapshot.account).toEqual(signedIn);

    await act(async () => { finishStatusRead(statusPayload({ loginExpired: true })); });
    expect(result.current.snapshot.account).toEqual(signedIn);
    expect(result.current.snapshot.pendingLogin).toBeUndefined();
  });

  it('does not poll again when the post-success status still names the same operation', async () => {
    vi.useFakeTimers();
    try {
      const client = fakeAccountClient();
      const username = 'refreshed-user';
      client.onboarding.status.mockResolvedValueOnce(unfinishedStatus())
        .mockResolvedValue({ ...unfinishedStatus(), username });
      client.auth.operation.get.mockResolvedValueOnce(operationReceipt('authenticated'))
        .mockImplementation(() => new Promise(() => undefined));
      const { actions } = createConnectedAccountPort(client, allowAll);
      const { result } = renderHook(() => useAccountSettings(actions));

      await act(async () => {});
      expect(result.current.snapshot.account).toEqual({ ...signedInExpired, username });
      expect(result.current.snapshot.pendingLogin).toEqual({ operationId: OPERATION_ID });
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });

      expect(client.onboarding.status).toHaveBeenCalledTimes(2);
      expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
    } finally {
      vi.useRealTimers();
    }
  });

  it('stops polling an unknown receipt with a stopped failure and lets 登录 start one renewal', async () => {
    vi.useFakeTimers();
    try {
      const client = fakeAccountClient(unfinishedStatus('unknown'));
      client.auth.operation.get.mockResolvedValueOnce(operationReceipt('unknown', null, {
        stage: 'stopped', device: null, identity: null,
        failure: { code: 'RENEWAL_FAILED', message: '续登未完成。' },
      })).mockImplementation(() => new Promise(() => undefined));
      client.auth.relogin.mockResolvedValue({
        ok: true, operationId: 'op-next-renewal', intent: 'login', owner: null,
        state: 'pending', verification: null,
      });
      vi.spyOn(window, 'open').mockReturnValue(null);
      const { actions } = createConnectedAccountPort(client, allowAll);
      renderWithNotifications(<LoginExpiredNotice accountActions={actions} onOpenSettings={vi.fn()} />);

      await act(async () => {});
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });

      expect(client.onboarding.status).toHaveBeenCalledTimes(1);
      expect(client.auth.operation.get).toHaveBeenCalledExactlyOnceWith({ operationId: OPERATION_ID });
      expect(client.auth.relogin).not.toHaveBeenCalled();
      expect(screen.getByText(EXPIRED_TITLE)).toBeInTheDocument();
      expect(screen.queryByText(PENDING_TITLE)).toBeNull();
      const login = screen.getByRole('button', { name: '登录' });
      expect(login).toBeEnabled();
      await act(async () => { fireEvent.click(login); });

      expect(client.auth.relogin).toHaveBeenCalledTimes(1);
      expect(client.auth.login.begin).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});

it('shows the unfinished renewal instead of another 登录 after an auth.operation.get reply is lost', async () => {
  const client = fakeAccountClient(statusPayload({ loginExpired: true }));
  client.onboarding.status.mockResolvedValueOnce(statusPayload({ loginExpired: true }))
    .mockResolvedValue(unfinishedStatus('unknown'));
  client.auth.relogin.mockResolvedValue({
    ok: true, operationId: OPERATION_ID, intent: 'login', owner: null,
    state: 'pending', verification: verificationPayload(),
  });
  client.auth.operation.get.mockRejectedValueOnce(new DomainError('IPC_TIMEOUT', 'timed out', null, {
    method: 'auth.operation.get', requestId: null, status: 504, dispatch: 'unknown',
    catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 0,
  })).mockResolvedValue(operationReceipt('unknown'));
  const open = vi.spyOn(window, 'open').mockReturnValue(null);
  const { actions } = createConnectedAccountPort(client, allowAll);
  renderWithNotifications(<LoginExpiredNotice accountActions={actions} onOpenSettings={vi.fn()} />);

  await userEvent.setup().click(await screen.findByRole('button', { name: '登录' }));
  expect(open).toHaveBeenCalledTimes(1);
  expect(client.auth.relogin).toHaveBeenCalledTimes(1);
  expect(client.auth.operation.get).toHaveBeenCalledWith(
    { operationId: OPERATION_ID }, expect.objectContaining({ budgetMs: expect.any(Number) }),
  );
  await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(2));

  expect(await screen.findByText(PENDING_TITLE)).toBeInTheDocument();
  expect(screen.getByText(PENDING_DETAIL)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '查看登录' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: '登录' })).toBeNull();
  expect(client.auth.relogin).toHaveBeenCalledTimes(1);
  expect(client.auth.login.begin).not.toHaveBeenCalled();
});

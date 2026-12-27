/**
 * Decision record (#2671 login-expired notice, 2026-12-24):
 * - Pins `projectAccountStatus` projection of `onboarding.status.loginExpired`
 *   (present as `true`, omitted, or any non-`true` value).
 * - Pins User Settings (`useUserSettingsController` + `UserSettingsView`) and
 *   Organisation Overview (`OrgOverviewRoute` + `LoginExpiredNotice` across
 *   desktop and compact phone viewports): two-line expiry copy, single
 *   `auth.relogin` dispatch with popup opened inside the click gesture,
 *   navigation from Organisation to User Settings to observe progress, notice
 *   removal once relogin completes, and silent status re-read on opening either
 *   page without loading flashes or extra reads during an active login.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useReducer, useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppShell } from '../../../src/app/AppShell';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry, type RouteModule } from '../../../src/app/routes';
import { deviceModule } from '../../../src/app/routes/device';
import { orgModule } from '../../../src/app/routes/org';
import type { MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import type { OnboardingStatusResult } from '../../../src/client/generated/types';
import {
  AccountSessionProvider,
  LOGIN_EXPIRED_COPY,
  LoginExpiredNotice,
  UserSettingsView,
  createConnectedAccountPort,
  useUserSettingsController,
  type AccountActions,
  type ThemeChoice,
} from '../../../src/features/account';
import { projectAccountStatus } from '../../../src/features/account/impl/connected-account-actions';
import { createOrgLiveSource } from '../../../src/features/org';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { pageRoute, type GuiPageWithoutRequiredParams, type GuiRoute } from '../../../src/state/routes';
import { renderWithNotifications } from '../../support/notify-harness';
import { orgBackendFor } from '../../support/org-backend';
import { notServed, orgList, orgPortDouble } from '../../support/org/shell-harness';

type AccountClient = Pick<GeneratedClient, 'auth' | 'onboarding'>;
const asClient = (client: FakeAccountClient) => client as unknown as AccountClient;
const asStatus = (value: object) => value as unknown as OnboardingStatusResult;
const allowAll: MethodAccess = () => ({ available: true });
const OWNER = 'owner@example.invalid';

interface FakeAccountClient {
  onboarding: { status: ReturnType<typeof vi.fn> };
  auth: {
    login: { begin: ReturnType<typeof vi.fn> };
    operation: { get: ReturnType<typeof vi.fn>; cancel: ReturnType<typeof vi.fn> };
    relogin: ReturnType<typeof vi.fn>;
    logout: ReturnType<typeof vi.fn>;
  };
}

function fakeAccountClient(initialExpired = false): FakeAccountClient {
  return {
    onboarding: {
      status: vi.fn(async () => statusPayload(initialExpired ? { loginExpired: true } : {})),
    },
    auth: {
      login: { begin: vi.fn() },
      operation: { get: vi.fn(), cancel: vi.fn() },
      relogin: vi.fn(),
      logout: vi.fn(),
    },
  };
}

function statusPayload(extra: Record<string, unknown> = {}) {
  return {
    ok: true,
    authenticated: true,
    deviceReady: true,
    initialized: true,
    nextActions: [],
    operations: [],
    owner: OWNER,
    phase: 'serving' as const,
    ...extra,
  };
}

function verificationPayload() {
  return {
    verificationUri: 'https://auth.example.invalid/device',
    userCode: 'ABCD-1234',
    expiresIn: 300,
    expiresAt: new Date(Date.now() + 300_000).toISOString(),
    intervalSeconds: 5,
  };
}

function loginOperationReceipt(state: 'pending' | 'authenticated', operationId = 'op-relogin') {
  return {
    ok: true,
    operation: {
      kind: 'login' as const,
      operationId,
      owner: state === 'authenticated' ? OWNER : null,
      receiptId: state === 'authenticated' ? 'receipt-relogin' : null,
      state,
      verification: verificationPayload(),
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

function defaultOrgSource() {
  const port = orgPortDouble((method) => {
    if (method === 'org.list') {
      return orgList([{ org: 'group-alpha', role: 'owner', current: true }]);
    }
    if (method === 'targets') {
      return { targets: [] };
    }
    return notServed(method);
  });
  return createOrgLiveSource(orgBackendFor(port), () => ({ available: true }));
}

function mountShell(accountActions: AccountActions, initialPage: GuiPageWithoutRequiredParams = 'chat') {
  let currentRoute: GuiRoute | null = null;
  let dispatchNavigate: ((route: GuiRoute) => void) | undefined;
  const chatModule: RouteModule = {
    id: 'conversations',
    pages: {
      chat: () => <section aria-label="对话探针"><h1>对话探针</h1></section>,
    },
    available: { chat: () => true },
  };
  const feedProbeModule: RouteModule = {
    id: 'feed',
    pages: {
      feed: () => <section aria-label="动态探针"><h1>动态探针</h1></section>,
    },
    available: { feed: () => true },
  };
  const registry = createRouteRegistry([chatModule, feedProbeModule, deviceModule, orgModule]);
  const capabilities: GuiCapabilities = {
    account: accountActions,
    orgSource: defaultOrgSource(),
  };

  function Harness() {
    const [state, dispatch] = useReducer(appReducer, undefined, () =>
      appReducer(createEmptyState(), { type: 'navigate', ...pageRoute(initialPage) }),
    );
    currentRoute = state.route ?? null;
    dispatchNavigate = (route) => dispatch({ type: 'navigate', ...route });
    return (
      <AppShell
        state={state}
        dispatch={dispatch}
        registry={registry}
      />
    );
  }

  const view = render(
    <GuiCapabilitiesProvider value={capabilities}>
      <Harness />
    </GuiCapabilitiesProvider>,
  );

  return {
    view,
    route: () => currentRoute,
    navigate: (route: GuiRoute) => {
      if (!dispatchNavigate) throw new Error('shell not mounted');
      dispatchNavigate(route);
    },
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('projectAccountStatus · loginExpired', () => {
  it('carries loginExpired when onboarding.status reports loginExpired === true', () => {
    const snapshot = projectAccountStatus(asStatus(statusPayload({ loginExpired: true })));
    expect(snapshot.account).toEqual({
      status: 'authenticated',
      owner: OWNER,
      loginExpired: true,
    });
  });

  it('omits loginExpired when onboarding.status has no loginExpired field', () => {
    const snapshot = projectAccountStatus(asStatus(statusPayload()));
    expect(snapshot.account).toEqual({
      status: 'authenticated',
      owner: OWNER,
    });
    expect('loginExpired' in snapshot.account).toBe(false);
  });

  it.each([false, null, undefined, 'true', 1, 0])(
    'omits loginExpired when onboarding.status.loginExpired is %j',
    (value) => {
      const snapshot = projectAccountStatus(asStatus(statusPayload({ loginExpired: value })));
      expect(snapshot.account).toEqual({
        status: 'authenticated',
        owner: OWNER,
      });
      expect('loginExpired' in snapshot.account).toBe(false);
    },
  );
});

describe('用户设置 · 登录已失效提示与重新登录', () => {
  it('renders no sign-in block when loginExpired is absent or not true', async () => {
    for (const payload of [statusPayload(), statusPayload({ loginExpired: false })]) {
      const client = fakeAccountClient();
      client.onboarding.status.mockResolvedValue(payload);
      const port = createConnectedAccountPort(asClient(client), allowAll);
      const view = renderWithNotifications(<SettingsProbe accountActions={port.actions} />);
      expect(await screen.findByRole('button', { name: /^账号与登录/ })).toBeInTheDocument();
      expect(screen.queryByRole('region', { name: '账号登录' })).toBeNull();
      expect(screen.queryByText(LOGIN_EXPIRED_COPY.title)).toBeNull();
      view.unmount();
    }
  });

  it('shows the two-line expiry block, calls auth.relogin once on click, and clears once relogin succeeds', async () => {
    const popup = { closed: false, opener: window, location: { href: 'about:blank', replace: vi.fn() }, close: vi.fn() };
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => popup as unknown as Window);
    const client = fakeAccountClient(true);
    let resolvePoll!: (value: ReturnType<typeof loginOperationReceipt>) => void;
    client.auth.relogin.mockResolvedValue({
      ok: true,
      operationId: 'op-relogin',
      intent: 'login',
      owner: null,
      state: 'pending',
      verification: verificationPayload(),
    });
    client.auth.operation.get.mockImplementation(
      () => new Promise((resolve) => { resolvePoll = resolve; }),
    );
    const port = createConnectedAccountPort(asClient(client), allowAll);

    renderWithNotifications(<SettingsProbe accountActions={port.actions} />);

    const region = await screen.findByRole('region', { name: '账号登录' });
    expect(within(region).getByRole('status')).toHaveTextContent(LOGIN_EXPIRED_COPY.title);
    expect(within(region).getByText(LOGIN_EXPIRED_COPY.detail)).toBeInTheDocument();
    expect(within(region).queryByText(/收发消息不受影响/)).toBeNull();
    expect(screen.getByRole('button', { name: /^账号与登录/ })).toBeInTheDocument();

    await userEvent.setup().click(within(region).getByRole('button', { name: '登录 mobe' }));

    expect(openSpy).toHaveBeenCalledTimes(1);
    expect(openSpy).toHaveBeenCalledWith('about:blank', '_blank');
    expect(client.auth.relogin).toHaveBeenCalledTimes(1);
    expect(client.auth.login.begin).not.toHaveBeenCalled();
    expect(await within(region).findByText(/请在浏览器完成登录或注册/)).toBeInTheDocument();

    client.onboarding.status.mockResolvedValue(statusPayload());
    await act(async () => {
      resolvePoll(loginOperationReceipt('authenticated'));
    });

    await waitFor(() => expect(screen.queryByRole('region', { name: '账号登录' })).toBeNull());
    expect(screen.queryByText(LOGIN_EXPIRED_COPY.title)).toBeNull();
    expect(client.auth.relogin).toHaveBeenCalledTimes(1);
  });
});

describe('组织页 · 登录已失效提示与跳转设置页', () => {
  it('renders nothing when loginExpired is absent or false', async () => {
    for (const extra of [{}, { loginExpired: false }]) {
      const client = fakeAccountClient();
      client.onboarding.status.mockResolvedValue(statusPayload(extra));
      const port = createConnectedAccountPort(asClient(client), allowAll);
      const view = renderWithNotifications(
        <LoginExpiredNotice accountActions={port.actions} onOpenSettings={vi.fn()} />,
      );
      await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(1));
      expect(screen.queryByText(LOGIN_EXPIRED_COPY.title)).toBeNull();
      expect(screen.queryByRole('button', { name: LOGIN_EXPIRED_COPY.action })).toBeNull();
      view.unmount();
    }
  });

  it('starts relogin and opens the popup inside the click before navigating to settings', async () => {
    const events: string[] = [];
    const popup = { closed: false, opener: window, location: { href: 'about:blank', replace: vi.fn() }, close: vi.fn() };
    vi.spyOn(window, 'open').mockImplementation(() => {
      events.push('popup');
      return popup as unknown as Window;
    });
    const client = fakeAccountClient(true);
    client.auth.relogin.mockImplementation(async () => {
      events.push('relogin');
      return {
        ok: true,
        operationId: 'op-order',
        intent: 'login',
        owner: null,
        state: 'pending',
        verification: verificationPayload(),
      };
    });
    client.auth.operation.get.mockImplementation(() => new Promise(() => undefined));
    const port = createConnectedAccountPort(asClient(client), allowAll);
    const onOpenSettings = vi.fn(() => {
      events.push('navigate');
    });

    const view = renderWithNotifications(
      <LoginExpiredNotice accountActions={port.actions} onOpenSettings={onOpenSettings} />,
    );
    await userEvent.setup().click(await screen.findByRole('button', { name: LOGIN_EXPIRED_COPY.action }));

    expect(events).toEqual(['popup', 'relogin', 'navigate']);
    expect(client.auth.relogin).toHaveBeenCalledTimes(1);
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  it.each([false, true])(
    'uses the same LoginExpiredNotice on OrgOverviewRoute (compact=%s), opens popup in click, navigates to settings for progress, and clears after success',
    async (compact) => {
      if (compact) {
        vi.stubGlobal('matchMedia', (media: string) => ({
          matches: media === '(max-width: 820px)',
          media,
          onchange: null,
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          addListener: vi.fn(),
          removeListener: vi.fn(),
          dispatchEvent: vi.fn(() => false),
        }));
      }

      const events: string[] = [];
      const popup = { closed: false, opener: window, location: { href: 'about:blank', replace: vi.fn() }, close: vi.fn() };
      vi.spyOn(window, 'open').mockImplementation(() => {
        events.push('popup');
        return popup as unknown as Window;
      });

      const client = fakeAccountClient(true);
      let resolvePoll!: (value: ReturnType<typeof loginOperationReceipt>) => void;
      client.auth.relogin.mockImplementation(async () => {
        events.push('relogin');
        return {
          ok: true,
          operationId: 'op-org-relogin',
          intent: 'login',
          owner: null,
          state: 'pending',
          verification: verificationPayload(),
        };
      });
      client.auth.operation.get.mockImplementation(
        () => new Promise((resolve) => { resolvePoll = resolve; }),
      );
      const port = createConnectedAccountPort(asClient(client), allowAll);

      const app = mountShell(port.actions, 'feed');
      await screen.findByRole('heading', { level: 1, name: '动态探针' });
      await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(1));

      act(() => app.navigate({ page: 'org' }));

      const orgPage = await screen.findByText(LOGIN_EXPIRED_COPY.title);
      expect(orgPage).toBeInTheDocument();
      expect(screen.getByText(LOGIN_EXPIRED_COPY.detail)).toBeInTheDocument();
      expect(screen.queryByText(/收发消息不受影响/)).toBeNull();
      const loginButton = screen.getByRole('button', { name: LOGIN_EXPIRED_COPY.action });

      const statusCallsBeforeClick = client.onboarding.status.mock.calls.length;
      await userEvent.setup().click(loginButton);
      events.push(`route:${app.route()?.page ?? 'none'}`);

      expect(events).toEqual(['popup', 'relogin', 'route:settings']);
      expect(client.auth.relogin).toHaveBeenCalledTimes(1);
      expect(client.auth.login.begin).not.toHaveBeenCalled();
      expect(app.route()).toEqual({ page: 'settings' });
      expect(client.onboarding.status).toHaveBeenCalledTimes(statusCallsBeforeClick);

      const settingsSignIn = await screen.findByRole('region', { name: '账号登录' });
      expect(await within(settingsSignIn).findByText(/请在浏览器完成登录或注册/)).toBeInTheDocument();

      client.onboarding.status.mockResolvedValue(statusPayload());
      await act(async () => {
        resolvePoll(loginOperationReceipt('authenticated', 'op-org-relogin'));
      });

      await waitFor(() => expect(screen.queryByRole('region', { name: '账号登录' })).toBeNull());
      expect(screen.queryByText(LOGIN_EXPIRED_COPY.title)).toBeNull();

      act(() => app.navigate({ page: 'feed' }));
      await screen.findByRole('heading', { level: 1, name: '动态探针' });
      const beforeReopenOrg = client.onboarding.status.mock.calls.length;
      act(() => app.navigate({ page: 'org' }));
      await waitFor(() => expect(document.querySelector('[data-page="org"]')).not.toBeNull());
      await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(beforeReopenOrg + 1));
      expect(screen.queryByText(LOGIN_EXPIRED_COPY.title)).toBeNull();

      app.view.unmount();
    },
  );
});

describe('账号状态读取时机 · 打开设置页或组织页重读且登录中不读', () => {
  it('reads once at startup, silently re-reads on opening settings or org without flashing loading, and skips re-reading while login runs', async () => {
    const client = fakeAccountClient(false);
    const port = createConnectedAccountPort(asClient(client), allowAll);

    const app = mountShell(port.actions, 'feed');
    await screen.findByRole('heading', { level: 1, name: '动态探针' });
    await waitFor(() => expect(client.onboarding.status).toHaveBeenCalledTimes(1));

    let finishSettingsRead!: (value: ReturnType<typeof statusPayload>) => void;
    client.onboarding.status.mockImplementationOnce(
      () => new Promise((resolve) => { finishSettingsRead = resolve; }),
    );

    act(() => app.navigate({ page: 'settings' }));
    expect(await screen.findByRole('button', { name: /^账号与登录/ })).toBeInTheDocument();
    expect(client.onboarding.status).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/正在读取/)).toBeNull();

    await act(async () => {
      finishSettingsRead(statusPayload({ loginExpired: true }));
    });
    const signInBlock = await screen.findByRole('region', { name: '账号登录' });
    expect(within(signInBlock).getByText(LOGIN_EXPIRED_COPY.title)).toBeInTheDocument();

    act(() => app.navigate({ page: 'feed' }));
    await screen.findByRole('heading', { level: 1, name: '动态探针' });
    expect(client.onboarding.status).toHaveBeenCalledTimes(2);

    let finishOrgRead!: (value: ReturnType<typeof statusPayload>) => void;
    client.onboarding.status.mockImplementationOnce(
      () => new Promise((resolve) => { finishOrgRead = resolve; }),
    );

    act(() => app.navigate({ page: 'org' }));
    await waitFor(() => expect(document.querySelector('[data-page="org"]')).not.toBeNull());
    expect(client.onboarding.status).toHaveBeenCalledTimes(3);
    expect(screen.queryByText(/正在读取账号|正在读取登录状态/)).toBeNull();

    await act(async () => {
      finishOrgRead(statusPayload({ loginExpired: true }));
    });
    expect(await screen.findByText(LOGIN_EXPIRED_COPY.title)).toBeInTheDocument();

    let finishPoll!: (value: ReturnType<typeof loginOperationReceipt>) => void;
    vi.spyOn(window, 'open').mockImplementation(() => null);
    client.auth.relogin.mockResolvedValue({
      ok: true,
      operationId: 'op-busy',
      intent: 'login',
      owner: null,
      state: 'pending',
      verification: verificationPayload(),
    });
    client.auth.operation.get.mockImplementation(
      () => new Promise((resolve) => { finishPoll = resolve; }),
    );

    await userEvent.setup().click(screen.getByRole('button', { name: LOGIN_EXPIRED_COPY.action }));
    expect(app.route()).toEqual({ page: 'settings' });
    expect(client.onboarding.status).toHaveBeenCalledTimes(3);

    act(() => app.navigate({ page: 'org' }));
    await waitFor(() => expect(document.querySelector('[data-page="org"]')).not.toBeNull());
    expect(client.onboarding.status).toHaveBeenCalledTimes(3);

    act(() => app.navigate({ page: 'settings' }));
    await screen.findByRole('region', { name: '账号登录' });
    expect(client.onboarding.status).toHaveBeenCalledTimes(3);

    client.onboarding.status.mockResolvedValue(statusPayload());
    await act(async () => {
      finishPoll(loginOperationReceipt('authenticated', 'op-busy'));
    });
    await waitFor(() => expect(screen.queryByRole('region', { name: '账号登录' })).toBeNull());

    app.view.unmount();
  });

  it('does not double-read at startup when AccountSessionProvider mounts directly with settings', async () => {
    const client = fakeAccountClient(true);
    const port = createConnectedAccountPort(asClient(client), allowAll);
    renderWithNotifications(
      <AccountSessionProvider actions={port.actions}>
        <SettingsProbe accountActions={port.actions} />
      </AccountSessionProvider>,
    );
    expect(await screen.findByText(LOGIN_EXPIRED_COPY.title)).toBeInTheDocument();
    expect(client.onboarding.status).toHaveBeenCalledTimes(1);
  });
});

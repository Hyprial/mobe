/*
 * Decision record (GUI rework F, 2026-12-08): the shell is `app/shell/Shell.tsx`; pages, popovers and sidebar
 * slots come from the route modules. They are mounted the way compositions do and asserted through roles
 * and names. Tests of the old rail's groups and separators were deleted with it; `Sidebar` has its own
 * file (`tests/app/sidebar.test.tsx`).
 * Decision record (GUI rework P4 layer D, 2026-12-09): 用户设置 is a list; 外观 is a sub-page. The device page is
 * reached from the sidebar's devices popover, and exists for a signed-in account with a device read; the
 * device-status card and its not-ready line are gone with the old page. Whether the devices trigger is drawn
 * without a device page is the shell's popover gate (P5).
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { vi } from 'vitest';
import { useReducer, type Dispatch } from 'react';
import { App } from '../src/App';
import { AppShell } from '../src/app/AppShell';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../src/app/capabilities';
import { createOrgLiveSource } from '../src/features/org';
import { appReducer, createEmptyState } from '../src/state/appReducer';
import { landingRoute, type GuiPage } from '../src/state/routes';
import type { AppAction } from '../src/state/types';
import { AUTHENTICATED_TEST_CAPABILITIES, demoFixtureState, signedInDeviceCapabilities } from './support/demo-baseline';

const AGENT_SOURCE = { agents: [], connections: [], organizations: [] };
const SIGNED_IN = AUTHENTICATED_TEST_CAPABILITIES;
const AGENT_DIRECTORY = { list: async () => [] };
const CHAT_ENTRY: GuiCapabilities = { ...SIGNED_IN, chatTargets: async () => [] };
const stubClient = () => ({
  org: {
    list: async () => ({ orgs: [] }),
    get: async () => { throw new Error('not used'); },
    members: async () => ({ members: [] }),
    invites: async () => ({ invites: [] }),
    create: async () => { throw new Error('not used'); },
    leave: async () => { throw new Error('not used'); },
  },
}) as unknown as Parameters<typeof createOrgLiveSource>[0];

function ShellHarness({ page = 'chat', hidden, agentSource = true, capabilities = SIGNED_IN, onDispatch }: {
  readonly page?: GuiPage;
  readonly hidden?: ReadonlySet<GuiPage>;
  readonly agentSource?: boolean;
  readonly capabilities?: GuiCapabilities;
  readonly onDispatch?: (dispatch: Dispatch<AppAction>) => void;
}) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', ...landingRoute(page) }));
  onDispatch?.(dispatch);
  return (
    <GuiCapabilitiesProvider value={agentSource ? { ...capabilities, agents: AGENT_DIRECTORY } : capabilities}>
      <AppShell
        state={state}
        dispatch={dispatch}
        hiddenPages={hidden}
      />
    </GuiCapabilitiesProvider>
  );
}

describe('app shell', () => {
  it('opens on the chat page with the sidebar and no development label', () => {
    render(<ShellHarness />);

    expect(screen.getByRole('navigation', { name: '侧栏' })).toBeInTheDocument();
    expect(document.querySelector('[data-page="chat"]')).not.toBeNull();
    expect(document.querySelector('main#main-content')).not.toBeNull();
    expect(document.body).not.toHaveTextContent(/演示|样例|fixture|占位服务/i);
  });

  it('shows no entry for a page no route module owns and leaks no backend diagnostics', () => {
    render(<ShellHarness />);

    expect(screen.queryByRole('button', { name: '任务' })).toBeNull();
    expect(screen.queryByTestId('stub-endpoint')).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/127\.0\.0\.1|not-wired|HTTP 501/);
  });

  it('opens settings from the account menu and marks the current destination', async () => {
    const user = userEvent.setup();
    render(<ShellHarness />);

    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('button', { name: '用户设置' }));
    expect(screen.getByRole('heading', { level: 1, name: '用户设置' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^外观/ }));
    expect(screen.getByRole('radio', { name: '跟随系统' })).toBeChecked();
    expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('settings');
  });

  it('keeps contacts out of global creation when only a directory is available', async () => {
    const user = userEvent.setup();
    render(<ShellHarness />);
    expect(screen.queryByRole('button', { name: '新建' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('menuitem', { name: '通讯录' }));
    expect(document.querySelector('[data-page="contacts"]')).not.toBeNull();
  });

  describe('a placeholder page offers no entry until its slice takes it over', () => {
    it('hides unavailable entity actions even with a contacts source', () => {
      render(<ShellHarness />);
      expect(screen.queryByRole('button', { name: '新建' })).toBeNull();
    });

    it('and offers no 新建 button at all when nothing reachable remains', () => {
      render(<ShellHarness agentSource={false} />);

      expect(screen.queryByRole('button', { name: '新建' })).toBeNull();
    });

    it('so the sidebar has no 动态 entry', () => {
      render(<ShellHarness />);

      expect(screen.queryByRole('button', { name: '动态' })).toBeNull();
    });

    it('and a route to one of them lands on the first page that is shown', () => {
      const { container } = render(<ShellHarness page="feed" capabilities={CHAT_ENTRY} />);
      expect(container.querySelector('[data-page="chat"]')).not.toBeNull();
      expect(screen.queryByRole('heading', { level: 1, name: '动态' })).toBeNull();
    });
  });

  it('omits contacts from the account without a directory', async () => {
    const user = userEvent.setup();
    render(<ShellHarness agentSource={false} />);
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    expect(screen.queryByRole('menuitem', { name: '通讯录' })).toBeNull();
  });

  it('with chat hidden too, shows the first available page for a route that is hidden', () => {
    const { container } = render(<ShellHarness page="feed" hidden={new Set<GuiPage>(['feed', 'chat'])} />);

    expect(container.querySelector('[data-page="contacts"]')).not.toBeNull();
    expect(screen.queryByRole('button', { name: '动态' })).toBeNull();
  });

  it('with chat hidden too, lands on settings when neither contacts nor the organisation has a source', () => {
    const { container } = render(<ShellHarness page="feed" hidden={new Set<GuiPage>(['feed', 'chat'])} agentSource={false} />);
    expect(container.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('settings');
  });

  it('falls back to the chat page, the default route, when the requested page is unavailable', () => {
    const { container } = render(<ShellHarness page="feed" hidden={new Set<GuiPage>(['feed'])} capabilities={CHAT_ENTRY} />);
    expect(container.querySelector('[data-page="chat"]')).not.toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: '聊天' })).toBeInTheDocument();
  });

  it('falls back to the chat page when the contacts page has no source', () => {
    const { container } = render(<ShellHarness page="contacts" agentSource={false} capabilities={CHAT_ENTRY} />);
    expect(container.querySelector('[data-page="chat"]')).not.toBeNull();
    expect(screen.queryByRole('heading', { level: 1, name: 'Agent' })).toBeNull();
  });

  it('with chat hidden too, lands on the organisation page when it is the first page with a source', async () => {
    const { container } = render(<ShellHarness page="feed" hidden={new Set<GuiPage>(['feed', 'chat'])} agentSource={false}
      capabilities={{ ...SIGNED_IN, orgSource: createOrgLiveSource(stubClient(), () => ({ available: true })) }} />);
    await waitFor(() => expect(container.querySelector('[data-page="org"]')).not.toBeNull());
  });

  it('shows the login-required page signed out, except on settings and device', async () => {
    const signedOut = {
      account: {
        ...SIGNED_IN.account,
        getAccountState: async () => ({ account: { status: 'unauthenticated' as const }, device: { status: 'ready' as const } }),
      },
    } as unknown as GuiCapabilities;
    const user = userEvent.setup();
    const first = render(<ShellHarness capabilities={signedOut} />);
    expect(screen.getByRole('button', { name: '去登录' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '退出本机登录' })).toBeNull();
    first.unmount();

    const second = render(<ShellHarness page="settings" capabilities={signedOut} />);
    expect(screen.queryByRole('button', { name: '去登录' })).toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: '用户设置' })).toBeInTheDocument();
    second.unmount();
    void user;
  });

  it('does not keep the device route while the account is signed out, even with a device read', async () => {
    const signedOut: GuiCapabilities = { ...signedInDeviceCapabilities(), account: {
      getAccountState: async () => ({ account: { status: 'unauthenticated' as const }, device: { status: 'not-ready' as const } }),
    } };
    const view = render(<ShellHarness page="device" capabilities={signedOut} />);
    await waitFor(() => expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).not.toBe('device'));
    expect(screen.queryByRole('button', { name: '设备' })).toBeNull();
    view.unmount();
  });

  it('opens the device page from the devices popover for a signed-in account with a device read', async () => {
    const user = userEvent.setup();
    render(<App capabilities={signedInDeviceCapabilities()} />);

    await user.click(await screen.findByRole('button', { name: '设备' }));
    await user.click(await screen.findByRole('button', { name: '这台设备 的设置' }));
    await waitFor(() => expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('device'));
    expect(screen.getByRole('heading', { level: 1, name: '这台设备' })).toBeInTheDocument();
  });

  it.each(['avatar', 'agent-edit'] as const)('lands on the chat page when only the page name %s was remembered', (page) => {
    const seen: string[] = [];
    render(<App initialState={demoFixtureState()} agentSeed={AGENT_SOURCE} capabilities={SIGNED_IN}
      initialPage={page} onPageChange={(next) => { if (seen[seen.length - 1] !== next) seen.push(next); }} />);
    expect(seen[0]).toBe('chat');
    expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('chat');
    expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).not.toBe(page);
  });

  it('returns to a remembered page that needs no parameters', () => {
    const seen: string[] = [];
    render(<App initialState={demoFixtureState()} agentSeed={AGENT_SOURCE} capabilities={SIGNED_IN}
      initialPage="settings" onPageChange={(next) => { if (seen[seen.length - 1] !== next) seen.push(next); }} />);
    expect(seen[0]).toBe('settings');
  });

  it('opens the contacts page when a source can serve it, and chat otherwise', async () => {
    const user = userEvent.setup();
    render(<App initialState={demoFixtureState()} capabilities={{ ...SIGNED_IN, agents: AGENT_DIRECTORY }} />);

    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('menuitem', { name: /通讯录/ }));
    expect(screen.getByRole('heading', { level: 1, name: '通讯录' })).toBeInTheDocument();
    expect(await screen.findByText('还没有 Agent')).toBeInTheDocument();

    const bare = render(<App initialState={{ ...demoFixtureState(), targets: [] }} capabilities={SIGNED_IN} />, { container: document.createElement('div') });
    expect(within(bare.container).queryByRole('heading', { level: 1, name: '通讯录' })).toBeNull();
    expect(within(bare.container).queryByRole('button', { name: '新建' })).toBeNull();
    bare.unmount();
  });

  it.each([['signed in', SIGNED_IN], ['signed out', {
    account: {
      getAccountState: async () => ({ account: { status: 'unauthenticated' as const }, device: { status: 'ready' as const } }),
    },
  } satisfies GuiCapabilities]] as const)('keeps one mounted notice across pages while %s', async (name, capabilities) => {
    let dispatch: Dispatch<AppAction> = () => {};
    render(<ShellHarness capabilities={capabilities} onDispatch={(next) => { dispatch = next; }} />);
    if (name === 'signed out') await screen.findByRole('button', { name: '去登录' });
    act(() => dispatch({ type: 'push-notice', tone: 'warning', text: '已退出登录，未提交加入申请。' }));
    const toast = screen.getByText('已退出登录，未提交加入申请。');
    const host = toast.closest('[role="status"]');
    expect(host).toHaveClass('toast-host');
    for (const page of ['settings', 'contacts', 'chat'] as const) {
      act(() => dispatch({ type: 'navigate', ...landingRoute(page) }));
      expect(screen.getByText('已退出登录，未提交加入申请。')).toBe(toast);
      expect(toast.closest('[role="status"]')).toBe(host);
    }
  });

  it('confirms logout in a dialog, cancelled and confirmed', async () => {
    const user = userEvent.setup();
    const logout = vi.fn(async () => ({ status: 'logged-out' as const, message: '已退出本机登录。' }));
    let signedIn = true;
    const capabilities: GuiCapabilities = {
      account: {
        getAccountState: async () => ({
          account: signedIn ? { status: 'authenticated' as const, owner: 'test@example.invalid' } : { status: 'unauthenticated' as const },
          device: { status: 'ready' as const },
        }),
        logoutAccount: async () => {
          signedIn = false;
          return logout();
        },
      },
    };
    render(<ShellHarness capabilities={capabilities} />);
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('menuitem', { name: '退出本机登录' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: '取消' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(logout).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.click(screen.getByRole('menuitem', { name: '退出本机登录' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '退出登录' }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: '去登录' })).toBeInTheDocument());
  });
});

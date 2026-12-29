/*
 * Decision record (GUI rework F, 2026-12-09): the shell's contract with the route modules, checked through the real
 * `AppShell` and a test route module. The shell is the only place that builds `ctx.shell` (ShellApi), so a promise
 * of it that nothing exercises is a promise that can silently be unmet: `toast`'s action was dropped, `beginTransition`
 * was never provided, and the default way back went to the chat page instead of the last conversation, all while the
 * type checks passed. Every case here drives the real shell with the product registry replaced by one test module.
 */
import { useEffect, useReducer, useState } from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AppShell } from '../../src/app/AppShell';
import { createBackendConnection } from '../../src/app/backend';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../src/app/capabilities';
import { createRouteRegistry, defineRouteModule, type RouteContext, type RouteModule, type ShellApi } from '../../src/app/routes';
import { orgModule } from '../../src/app/routes/org';
import type { ReactNode } from 'react';
import { appReducer, createEmptyState } from '../../src/state/appReducer';
import { cleanup } from '@testing-library/react';
import type { AppState } from '../../src/state/types';
import type { GuiPage, GuiPageWithoutRequiredParams, ShellPopover } from '../../src/state/routes';
import { createOrgLiveSource } from '../../src/features/org';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../support/demo-baseline';
import { ObjectOrgPill } from '../../src/components/shell';
import { COMPACT_QUERY } from '../../src/app/shell/use-compact-layout';
import { createUnwiredGateway, UNWIRED_SNAPSHOT, useOrgDomain } from '../../src/features/org';

type Probe = RouteContext & { readonly route: { readonly page: 'feed' } };

let shell: ShellApi | undefined;
const renders: Probe[] = [];

afterEach(() => vi.unstubAllGlobals());

const probeModule: RouteModule = {
  id: 'feed',
  pages: {
    feed: (ctx) => {
      shell = ctx.shell;
      renders.push(ctx as Probe);
      return <h1>探针页</h1>;
    },
  },
};

const registry = createRouteRegistry([probeModule]);
const AGENT_DIRECTORY = { list: async () => [] };

let changeIdentity: ((identity: string) => void) | undefined;
let routeNow: unknown = undefined;
/** Renders the committed route next to the shell: `ctx.shell` is captured while a page renders and goes stale once it unmounts. */
function RouteProbe({ state }: { readonly state: AppState }) {
  routeNow = state.route ?? null;
  return null;
}
const rerenderIdentity = (identity: string): void => {
  if (!changeIdentity) throw new Error('the harness is not mounted');
  changeIdentity(identity);
};

function Harness({
  capabilities = AUTHENTICATED_TEST_CAPABILITIES,
  path = [],
  identity,
}: {
  readonly capabilities?: GuiCapabilities;
  readonly path?: readonly Parameters<typeof appReducer>[1][];
  readonly identity?: string;
}) {
  const initial = [ { type: 'navigate', page: 'feed' } as const, ...path ].reduce(appReducer, createEmptyState());
  const [state, dispatch] = useReducer(appReducer, undefined, () => initial);
  const [reported, setReported] = useState<string | undefined>(identity);
  changeIdentity = setReported;
  useEffect(() => {
    if (reported !== undefined) dispatch({ type: 'session-identity', identity: reported });
  }, [reported]);
  useEffect(() => () => { shell = undefined; renders.length = 0; changeIdentity = undefined; routeNow = undefined; }, []);
  return (
    <GuiCapabilitiesProvider value={capabilities}>
      <RouteProbe state={state} />
      <AppShell state={state} dispatch={dispatch} registry={registry} hiddenPages={new Set(['settings'])} />
    </GuiCapabilitiesProvider>
  );
}

const currentShell = (): ShellApi => {
  if (!shell) throw new Error('the test module was not rendered');
  return shell;
};

/** The account state is read asynchronously, and a page module renders only once it is known: wait for the page. */
const renderReady = async (ui: ReactNode): Promise<ShellApi> => {
  render(ui);
  await screen.findByRole('heading', { level: 1, name: '探针页' });
  return currentShell();
};

describe('the avatar draft store', () => {
  const setDraft = (api: ShellApi, imageId: string) => api.avatarDraft.set('agent:a1', { look: null, imageId });

  it('keeps a draft across renders and lets a module read, replace and clear it', async () => {
    const api = await renderReady(<Harness />);
    expect(api.avatarDraft.get('agent:a1')).toBeUndefined();
    setDraft(api, 'image-1');
    expect(currentShell().avatarDraft.get('agent:a1')).toEqual({ look: null, imageId: 'image-1' });
    setDraft(api, 'image-2');
    expect(currentShell().avatarDraft.get('agent:a1')).toEqual({ look: null, imageId: 'image-2' });
    currentShell().avatarDraft.clear('agent:a1');
    expect(currentShell().avatarDraft.get('agent:a1')).toBeUndefined();
  });

  it('is empty for a new identity: the previous account’s uploaded image is not handed on', async () => {
    const api = await renderReady(<Harness />);
    setDraft(api, 'image-1');
    expect(currentShell().avatarDraft.get('agent:a1')).toEqual({ look: null, imageId: 'image-1' });
    act(() => { api.setCurrentOrgId('org-1'); });
    expect(currentShell().avatarDraft.get('agent:a1')).toEqual({ look: null, imageId: 'image-1' });
    rerenderIdentity('someone-else');
    await waitFor(() => expect(currentShell().avatarDraft.get('agent:a1')).toBeUndefined());
  });
});

describe('shell.beginTransition', () => {
  it('hands the connection’s transition to the modules', async () => {
    const beginTransition = vi.fn();
    const api = await renderReady(<Harness capabilities={{ ...AUTHENTICATED_TEST_CAPABILITIES, beginTransition }} />);
    expect(typeof api.beginTransition).toBe('function');
    api.beginTransition!();
    expect(beginTransition).toHaveBeenCalledTimes(1);
  });

  it('stays undefined where the connection has none, so a module hides what needs it', async () => {
    const api = await renderReady(<Harness />);
    expect(api.beginTransition).toBeUndefined();
  });
});

describe('ctx.composition', () => {
  it('carries the Agent seed and gateway only: no chat runtime reaches a module', async () => {
    await renderReady(<Harness />);
    const composition = renders.at(-1)?.composition;
    expect(composition && Object.keys(composition).sort()).toEqual(['agentSeed']);
  });
});

describe('the connected capabilities hand the connection’s transition on', () => {
  const connectionWith = (beginTransition?: (reason: string) => void) => createBackendConnection({
    async invoke<TResult>(): Promise<TResult> { throw new Error('no method is called here'); },
  }, { interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: 'g1', catalogDigest: 'sha256:catalog' } as never, beginTransition ? { beginTransition } : {});

  it('as a reconnect', () => {
    const beginTransition = vi.fn();
    createConnectedGuiCapabilities(connectionWith(beginTransition)).beginTransition!();
    expect(beginTransition).toHaveBeenCalledTimes(1);
    expect(beginTransition).toHaveBeenCalledWith('reconnect');
  });

  it('and not at all where the connection has none', () => {
    expect('beginTransition' in createConnectedGuiCapabilities(connectionWith())).toBe(false);
  });

  const servingConnection = (methods: readonly string[], beginTransition: (reason: string) => void) => createBackendConnection({
    async invoke<TResult>(): Promise<TResult> { throw new Error('no method is called here'); },
  }, {
    interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: 'g1', catalogDigest: 'sha256:catalog',
    methods: methods.map(name => ({ name, callable: true, state: 'available', mutates: false })),
  } as never, { beginTransition });

  it('only while the served catalog admits daemon.restart, the one action it precedes', () => {
    const mobileCatalog = ['conversations.history', 'conversations.list', 'conversations.post', 'daemon.status', 'message.send'];
    expect('beginTransition' in createConnectedGuiCapabilities(servingConnection(mobileCatalog, vi.fn()))).toBe(false);
    const beginTransition = vi.fn();
    createConnectedGuiCapabilities(servingConnection([...mobileCatalog, 'daemon.restart'], beginTransition)).beginTransition!();
    expect(beginTransition).toHaveBeenCalledWith('reconnect');
  });
});

describe('the organisation page’s availability', () => {
  const domainSeen: { provided: boolean; status: string }[] = [];
  let orgShell: ShellApi | undefined;
  const orgModule: RouteModule = {
    id: 'org',
    pages: {
      org: (ctx) => {
        orgShell = ctx.shell;
        return <h1>组织探针页</h1>;
      },
    },
    available: {
      org: () => {
        const domain = useOrgDomain();
        domainSeen.push({ provided: domain.provided, status: domain.snapshot.status });
        return true;
      },
    },
  };
  const orgRegistry = createRouteRegistry([orgModule]);
  const OrgHarness = ({ capabilities = AUTHENTICATED_TEST_CAPABILITIES }: { readonly capabilities?: GuiCapabilities }) => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'org' }));
    useEffect(() => () => { orgShell = undefined; domainSeen.length = 0; }, []);
    return (
      <GuiCapabilitiesProvider value={capabilities}>
        <AppShell state={state} dispatch={dispatch} registry={orgRegistry} hiddenPages={new Set<GuiPage>(['settings'])} />
      </GuiCapabilitiesProvider>
    );
  };

  it('is the org module’s rule alone: the shell adds none of its own', async () => {
    render(<OrgHarness />);
    await screen.findByRole('heading', { level: 1, name: '组织探针页' });
    expect(orgShell?.route).toEqual({ page: 'org' });
  });

  it('reads the organisation domain the shell provides', async () => {
    render(<OrgHarness />);
    await screen.findByRole('heading', { level: 1, name: '组织探针页' });
    expect(domainSeen.length).toBeGreaterThan(0);
    expect(domainSeen.every((seen) => seen.provided)).toBe(true);
    expect(domainSeen.at(-1)).toEqual({ provided: true, status: 'unwired' });
  });
});

describe('the product org module’s availability rule', () => {
  const source = (status: 'ready' | 'unwired') => ({ initial: { ...UNWIRED_SNAPSHOT, status }, createGateway: () => createUnwiredGateway() });
  const orgStub = {
    org: {
      list: async () => ({ orgs: [] }), get: async () => { throw new Error('not used'); },
      members: async () => ({ members: [] }), invites: async () => ({ invites: [] }),
      create: async () => { throw new Error('not used'); }, leave: async () => { throw new Error('not used'); },
    },
  } as never;
  const served = () => createOrgLiveSource(orgStub, () => ({ available: true }));
  const signedOut = {
    ...AUTHENTICATED_TEST_CAPABILITIES.account,
    getAccountState: async () => ({ account: { status: 'unauthenticated' as const }, device: { status: 'not-ready' as const } }),
  };
  const probed = createRouteRegistry([{ ...orgModule, pages: { ...orgModule.pages, org: () => <h1>探针页</h1> } } as RouteModule]);
  const mount = (capabilities: GuiCapabilities) => {
    if (!orgModule.available?.org) throw new Error('the org module offers no availability rule for its page');
    const Harness = () => {
      const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'org' }));
      return <AppShell state={state} dispatch={dispatch} registry={probed} />;
    };
    return <GuiCapabilitiesProvider value={capabilities}><Harness /></GuiCapabilitiesProvider>;
  };
  const shellPage = () => document.querySelector('.app-frame')?.getAttribute('data-shell-page');

  it('hides the page while the domain is unwired, as the shell used to', async () => {
    render(mount({ ...AUTHENTICATED_TEST_CAPABILITIES, orgSource: source('unwired') }));
    await waitFor(() => expect(shellPage()).not.toBe('org'));
    expect(screen.queryByRole('heading', { level: 1, name: '探针页' })).toBeNull();
  });

  it('shows the page once a source is there, which the shell used to decide by the source’s initial status', async () => {
    render(mount({ ...AUTHENTICATED_TEST_CAPABILITIES, orgSource: source('ready') }));
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(shellPage()).toBe('org');
  });

  describe('signed out, under a connection that serves the organisation', () => {
    const mountCounting = (account: GuiCapabilities['account']) => {
      let rendered = 0;
      const counting = createRouteRegistry([{ ...orgModule, pages: { ...orgModule.pages, org: () => { rendered += 1; return <h1>探针页</h1>; } } } as RouteModule]);
      const Harness = () => {
        const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'org' }));
        return <AppShell state={state} dispatch={dispatch} registry={counting} />;
      };
      render(
        <GuiCapabilitiesProvider value={{ ...AUTHENTICATED_TEST_CAPABILITIES, account, orgSource: served() }}>
          <Harness />
        </GuiCapabilitiesProvider>,
      );
      return () => rendered;
    };

    it('the page is never rendered', async () => {
      const renders = mountCounting(signedOut);
      await waitFor(() => expect(document.body.textContent).not.toMatch(/账号状态未确认|正在读取/));
      expect(renders()).toBe(0);
      expect(shellPage()).not.toBe('org');
    });

    it('and the same composition renders it once signed in, so the count above can count', async () => {
      const renders = mountCounting(AUTHENTICATED_TEST_CAPABILITIES.account);
      await screen.findByRole('heading', { level: 1, name: '探针页' });
      expect(renders()).toBeGreaterThan(0);
    });
  });

  it('offers no 邀请成员 signed out, where the shell used to offer the organisation under a connection that served it', async () => {
    const Product = () => {
      const [state, dispatch] = useReducer(appReducer, createEmptyState());
      return <AppShell state={state} dispatch={dispatch} />;
    };
    render(
      <GuiCapabilitiesProvider value={{ account: signedOut, agents: AGENT_DIRECTORY, orgSource: served() }}>
        <Product />
      </GuiCapabilitiesProvider>,
    );
    await screen.findByRole('button', { name: '立即加入' });
    const sidebar = within(screen.getByRole('navigation', { name: '侧栏' }));
    expect(sidebar.queryByRole('button', { name: '服务' })).toBeNull();
    await userEvent.setup().click(sidebar.getByRole('button', { name: '我的账号' }));
    const menu = within(screen.getByRole('menu', { name: '账号' }));
    expect(menu.getByRole('menuitem', { name: /^通讯录/ })).toBeInTheDocument();
    expect(menu.queryByRole('menuitem', { name: /邀请成员/ })).toBeNull();
  });
});

describe('the organisation pill of an object panel', () => {
  const compactSeen: boolean[] = [];
  const pillModule: RouteModule = {
    id: 'org',
    pages: { contacts: () => <h1>探针页</h1> },
    panels: {
      agent: ({ subject }) => <ObjectOrgPill subject={subject} />,
    },
    objectOrgPill: (ctx) => {
      compactSeen.push(ctx.shell.compact);
      return <span>组织胶囊</span>;
    },
  };
  const pillRegistry = createRouteRegistry([pillModule]);
  const PillHarness = () => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(appReducer(createEmptyState(), { type: 'navigate', page: 'contacts' }),
      { type: 'shell-panel', subject: { kind: 'agent', agentId: 'a1' } }));
    return (
      <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
        <AppShell state={state} dispatch={dispatch} registry={pillRegistry} />
      </GuiCapabilitiesProvider>
    );
  };

  it('learns that the window became a phone without the panel being reopened', async () => {
    let matches = false;
    const listeners = new Set<(event: { matches: boolean }) => void>();
    vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
      get matches() { return query === COMPACT_QUERY && matches; },
      media: query,
      addEventListener: (_: 'change', listener: (event: { matches: boolean }) => void) => { listeners.add(listener); },
      removeEventListener: (_: 'change', listener: (event: { matches: boolean }) => void) => { listeners.delete(listener); },
    })));
    try {
      render(<PillHarness />);
      await screen.findByRole('heading', { level: 1, name: '探针页' });
      expect(compactSeen.length).toBeGreaterThan(0);
      expect(compactSeen.at(-1)).toBe(false);
      matches = true;
      for (const listener of listeners) listener({ matches });
      await waitFor(() => expect(document.querySelector('.app-frame')?.classList.contains('app-frame--panel') && matches));
      expect(compactSeen.at(-1)).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('the ⌘K listener', () => {
  const searchModule: RouteModule = { id: 'conversations', pages: { chat: () => <h1>探针页</h1> }, popovers: { search: () => <div>搜索</div> } };
  const searchRegistry = createRouteRegistry([searchModule]);
  const SearchHarness = () => {
    const [state, dispatch] = useReducer(appReducer, createEmptyState());
    return (
      <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
        <button onClick={() => dispatch({ type: 'shell-sidebar-collapsed', collapsed: true })}>折叠</button>
        <AppShell state={state} dispatch={dispatch} registry={searchRegistry} />
      </GuiCapabilitiesProvider>
    );
  };

  it('is registered once and not again on every render of the shell', async () => {
    const add = vi.spyOn(document, 'addEventListener');
    const user = userEvent.setup();
    try {
      render(<SearchHarness />);
      await screen.findByRole('heading', { level: 1, name: '探针页' });
      const registrations = () => add.mock.calls.filter(([type]) => type === 'keydown').length;
      const before = registrations();
      expect(before).toBeGreaterThan(0);
      for (let round = 0; round < 3; round += 1) await user.click(screen.getByRole('button', { name: '折叠' }));
      expect(registrations()).toBe(before);
      await user.keyboard('{Meta>}k{/Meta}');
      expect(screen.getByText('搜索')).toBeInTheDocument();
    } finally {
      add.mockRestore();
    }
  });
});

describe('the organisation switcher popover', () => {
  const pillModule = (withSwitcher: boolean): RouteModule => ({
    id: 'conversations',
    pages: { chat: () => <h1>探针页</h1> },
    sidebar: {
      orgPill: (ctx) => (
        <button type="button" aria-haspopup="dialog" aria-expanded={ctx.shell.popover === 'org-switcher'}
          onClick={() => ctx.shell.openPopover('org-switcher')}>当前组织，点击切换</button>
      ),
    },
    ...(withSwitcher ? { popovers: { 'org-switcher': () => <div>你所在的组织</div> } } : {}),
  });
  const PillHarness = ({ withSwitcher }: { readonly withSwitcher: boolean }) => {
    const [state, dispatch] = useReducer(appReducer, createEmptyState());
    return (
      <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
        <AppShell state={state} dispatch={dispatch} registry={createRouteRegistry([pillModule(withSwitcher)])} />
      </GuiCapabilitiesProvider>
    );
  };

  it('anchors the module’s switcher under the pill, and the pill reads shell.popover for aria-expanded', async () => {
    const user = userEvent.setup();
    render(<PillHarness withSwitcher />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    const sidebar = screen.getByRole('navigation', { name: '侧栏' });
    const pill = within(sidebar).getByRole('button', { name: '当前组织，点击切换' });
    expect(pill).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('你所在的组织')).toBeNull();
    await user.click(pill);
    expect(within(sidebar).getByText('你所在的组织')).toBeInTheDocument();
    expect(within(sidebar).getByRole('button', { name: '当前组织，点击切换' })).toHaveAttribute('aria-expanded', 'true');
    await user.keyboard('{Escape}');
    expect(screen.queryByText('你所在的组织')).toBeNull();
    expect(within(sidebar).getByRole('button', { name: '当前组织，点击切换' })).toHaveAttribute('aria-expanded', 'false');
  });

  it('still draws the pill where no module supplies the switcher', async () => {
    render(<PillHarness withSwitcher={false} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    const sidebar = screen.getByRole('navigation', { name: '侧栏' });
    expect(within(sidebar).getByRole('button', { name: '当前组织，点击切换' })).toBeInTheDocument();
  });
});

describe('a popover gated by a page', () => {
  const GateHarness = ({ module, opened }: { readonly module: RouteModule; readonly opened?: ShellPopover }) => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => (opened
      ? appReducer(createEmptyState(), { type: 'shell-popover', popover: opened })
      : createEmptyState()));
    const [registry] = useState(() => createRouteRegistry([module]));
    return (
      <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
        <AppShell state={state} dispatch={dispatch} registry={registry} />
      </GuiCapabilitiesProvider>
    );
  };
  const sidebarButton = (container: HTMLElement, name: RegExp) =>
    within(container.querySelector('.app-sidebar') as HTMLElement).queryByRole('button', { name });
  const bellModule = (shown: boolean) => defineRouteModule({
    id: 'feed',
    pages: { chat: () => <h1>探针页</h1>, notifications: () => <h1>通知页</h1> },
    available: { notifications: () => shown },
    popovers: { notifications: () => <div>通知内容</div> },
  });
  const devicesModule = (shown: boolean) => defineRouteModule({
    id: 'device',
    pages: { chat: () => <h1>探针页</h1>, device: () => <h1>设备页</h1> },
    available: { device: () => shown },
    popovers: { devices: { render: () => <div>设备弹层</div>, gatedBy: 'device' } },
  });
  const dialogModule = (shown: boolean) => defineRouteModule({
    id: 'org',
    pages: { chat: () => <h1>探针页</h1>, org: () => <h1>组织页</h1> },
    available: { org: () => shown },
    popovers: { 'org-dialog': { render: () => <div>组织对话框</div>, gatedBy: 'org' } },
  });

  it('defaults to the page of the same name: no bell while the module hides the notifications page', async () => {
    const view = render(<GateHarness module={bellModule(false)} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(sidebarButton(view.container, /^通知/)).toBeNull();
    view.unmount();
  });

  it('defaults to the page of the same name: the bell is drawn while that page is shown', async () => {
    const view = render(<GateHarness module={bellModule(true)} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(sidebarButton(view.container, /^通知/)).not.toBeNull();
    view.unmount();
  });

  it('follows an explicit gatedBy page: no devices popover while the device page is hidden', async () => {
    const view = render(<GateHarness module={devicesModule(false)} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(sidebarButton(view.container, /^设备/)).toBeNull();
    view.unmount();
  });

  it('follows an explicit gatedBy page: the devices popover opens while the device page is shown', async () => {
    const user = userEvent.setup();
    const view = render(<GateHarness module={devicesModule(true)} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    const trigger = sidebarButton(view.container, /^设备/);
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    await user.click(trigger as HTMLElement);
    expect(await screen.findByText('设备弹层')).toBeInTheDocument();
    view.unmount();
  });

  it('gates a modal popover too: an open org dialog is not drawn while its gatedBy page is hidden', async () => {
    const view = render(<GateHarness module={dialogModule(false)} opened="org-dialog" />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(screen.queryByText('组织对话框')).toBeNull();
    view.unmount();
  });

  it('gates a modal popover too: the open org dialog is drawn while its gatedBy page is shown', async () => {
    const view = render(<GateHarness module={dialogModule(true)} opened="org-dialog" />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(screen.getByText('组织对话框')).toBeInTheDocument();
    view.unmount();
  });
});

const served = (callable: readonly string[]) => (method: string) =>
  ({ available: callable.includes(method), ...(callable.includes(method) ? {} : { code: 'METHOD_NOT_AVAILABLE' }) });
const CLIENT = { tag: 'the client the capabilities carry' } as never;
const wired = (callable: readonly string[]): GuiCapabilities => ({
  ...AUTHENTICATED_TEST_CAPABILITIES,
  client: CLIENT,
  methodAccess: served(callable),
});

describe('ctx.canCall', () => {
  const canCallModule = defineRouteModule({
    id: 'feed',
    pages: {
      feed: (ctx) => {
        shell = ctx.shell;
        renders.push(ctx as Probe);
        return <h1>探针页</h1>;
      },
    },
  });
  const canCallRegistry = createRouteRegistry([canCallModule]);
  const CanCallHarness = ({ capabilities }: { readonly capabilities: GuiCapabilities }) => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'feed' }));
    return (
      <GuiCapabilitiesProvider value={capabilities}>
        <AppShell state={state} dispatch={dispatch} registry={canCallRegistry} />
      </GuiCapabilitiesProvider>
    );
  };
  const lastContext = (): RouteContext => {
    if (renders.length === 0) throw new Error('the test module was not rendered');
    return renders.at(-1)!;
  };

  it('answers from the served catalog: a served method yes, an unserved one no', async () => {
    render(<CanCallHarness capabilities={wired(['agent.list'])} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    const { canCall } = lastContext();
    expect(canCall('agent.list')).toBe(true);
    expect(canCall('agent.create')).toBe(false);
  });

  it('is false for every method where no catalog is connected', async () => {
    render(<CanCallHarness capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(lastContext().canCall('agent.list')).toBe(false);
  });

  it('reaches availability functions and pages as the same answer', async () => {
    let availableSaw: boolean | undefined;
    const module: RouteModule = {
      ...canCallModule,
      pages: { feed: () => <h1>探针页</h1> },
      available: { feed: (ctx) => { availableSaw = ctx.canCall('agent.list'); return true; } },
    };
    const registry = createRouteRegistry([module]);
    const Harness = () => {
      const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'feed' }));
      return (
        <GuiCapabilitiesProvider value={wired(['agent.list'])}>
          <AppShell state={state} dispatch={dispatch} registry={registry} />
        </GuiCapabilitiesProvider>
      );
    };
    render(<Harness />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(availableSaw).toBe(true);
  });
});

describe('createPorts', () => {
  const built: { client: unknown; hasAccess: boolean }[] = [];
  const portsModule = defineRouteModule({
    id: 'feed',
    createPorts: ({ client, methodAccess }) => {
      const ports = { builtWith: client, answers: methodAccess('agent.list').available };
      built.push({ client, hasAccess: ports.answers });
      return ports;
    },
    pages: { feed: (ctx) => <span data-testid="ports" data-ports={ctx.ports === undefined ? 'none' : 'some'} /> },
    available: { feed: () => true },
  });
  const portsRegistry = createRouteRegistry([portsModule]);
  const PortsHarness = ({ capabilities }: { readonly capabilities: GuiCapabilities }) => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'feed' }));
    const [folded, setFolded] = useState(false);
    return (
      <GuiCapabilitiesProvider value={capabilities}>
        <button onClick={() => setFolded(true)}>重渲染</button>
        <span data-folded={String(folded)} />
        <AppShell state={state} dispatch={dispatch} registry={portsRegistry} />
      </GuiCapabilitiesProvider>
    );
  };

  it('builds a module’s ports once per connection, with the client the capabilities carry', async () => {
    built.length = 0;
    const user = userEvent.setup();
    const view = render(<PortsHarness capabilities={wired(['agent.list'])} />);
    await waitFor(() => expect(view.getByTestId('ports').dataset.ports).toBe('some'));
    expect(built).toHaveLength(1);
    expect(built[0]).toEqual({ client: CLIENT, hasAccess: true });
    for (let round = 0; round < 3; round += 1) await user.click(screen.getByRole('button', { name: '重渲染' }));
    expect(built).toHaveLength(1);
    view.unmount();
  });

  it('builds them again for a new connection', async () => {
    built.length = 0;
    const first = render(<PortsHarness capabilities={wired(['agent.list'])} />);
    await waitFor(() => expect(first.getByTestId('ports').dataset.ports).toBe('some'));
    const holder = document.createElement('div');
    document.body.appendChild(holder);
    const second = render(<PortsHarness capabilities={wired(['agent.list'])} />, { container: holder });
    await waitFor(() => expect(second.getByTestId('ports').dataset.ports).toBe('some'));
    expect(built).toHaveLength(2);
    expect(built[1]).toEqual({ client: CLIENT, hasAccess: true });
    first.unmount();
    second.unmount();
    holder.remove();
  });

  it('builds none where the connection carries no client, and a module then sees no ports', async () => {
    built.length = 0;
    const view = render(<PortsHarness capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
    await waitFor(() => expect(view.getByTestId('ports').dataset.ports).toBe('none'));
    expect(built).toHaveLength(0);
    view.unmount();
  });

  it('builds none where no catalog is served, even with a client', async () => {
    built.length = 0;
    const view = render(<PortsHarness capabilities={{ ...AUTHENTICATED_TEST_CAPABILITIES, client: CLIENT }} />);
    await waitFor(() => expect(view.getByTestId('ports').dataset.ports).toBe('none'));
    expect(built).toHaveLength(0);
    view.unmount();
  });

  it('hands a module only its own ports', async () => {
    const seen: unknown[] = [];
    const first = defineRouteModule({
      id: 'feed',
      createPorts: () => ({ mine: 'feed' }),
      pages: { feed: (ctx) => { seen.push(ctx.ports); return <h1>探针页</h1>; } },
    });
    const second = defineRouteModule({
      id: 'org',
      createPorts: () => ({ mine: 'org' }),
      pages: { contacts: (ctx) => { seen.push(ctx.ports); return null; } },
    });
    const registry = createRouteRegistry([first, second]);
    const Harness = () => {
      const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'feed' }));
      return (
        <GuiCapabilitiesProvider value={wired(['agent.list'])}>
          <AppShell state={state} dispatch={dispatch} registry={registry} />
        </GuiCapabilitiesProvider>
      );
    };
    render(<Harness />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    expect(seen.length).toBeGreaterThan(0);
    expect(seen.every((ports) => (ports as { mine: string }).mine === 'feed')).toBe(true);
  });
});

describe('the shell state a module reaches through ctx.shell', () => {
  it('currentOrgId reads the reducer and setCurrentOrgId writes it', async () => {
    const api = await renderReady(<Harness />);
    expect(api.currentOrgId).toBeNull();
    act(() => { api.setCurrentOrgId('org-1'); });
    expect(currentShell().currentOrgId).toBe('org-1');
    act(() => { currentShell().setCurrentOrgId(null); });
    expect(currentShell().currentOrgId).toBeNull();
  });

  it('openPanel writes the object panel subject and opens the panel slot of the module that owns it', async () => {
    let panelShell: ShellApi | undefined;
    const panelModule = defineRouteModule({
      id: 'org',
      pages: { contacts: (ctx) => { panelShell = ctx.shell; return <h1>探针页</h1>; } },
      panels: { agent: ({ subject }) => <aside aria-label="对象面板">{subject.kind === 'agent' ? subject.agentId : 'not an agent'}</aside> },
    });
    const registry = createRouteRegistry([panelModule]);
    const Harness = () => {
      const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'contacts' }));
      return (
        <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
          <AppShell state={state} dispatch={dispatch} registry={registry} />
        </GuiCapabilitiesProvider>
      );
    };
    render(<Harness />);
    await screen.findByRole('heading', { level: 1, name: '探针页' });
    const api = (): ShellApi => {
      if (!panelShell) throw new Error('the panel test module was not rendered');
      return panelShell;
    };
    expect(screen.queryByRole('complementary', { name: '对象面板' })).toBeNull();
    expect(document.querySelector('.app-frame')?.classList.contains('app-frame--panel')).toBe(false);
    act(() => { api().openPanel({ kind: 'agent', agentId: 'agent-7' }); });
    expect(screen.getByRole('complementary', { name: '对象面板' })).toHaveTextContent('agent-7');
    expect(document.querySelector('.app-frame')?.classList.contains('app-frame--panel')).toBe(true);
    act(() => { api().openPanel(null); });
    expect(screen.queryByRole('complementary', { name: '对象面板' })).toBeNull();
    expect(document.querySelector('.app-frame')?.classList.contains('app-frame--panel')).toBe(false);
  });

  it('draws no panel for a subject kind that no module owns, and the frame then has no panel', async () => {
    const api = await renderReady(<Harness />);
    act(() => { api.openPanel({ kind: 'person', userId: 'u-1' }); });
    expect(document.querySelector('.app-panel')).toBeNull();
    expect(document.querySelector('.app-frame')?.classList.contains('app-frame--panel')).toBe(false);
  });

  it('toast queues a success notice that keeps its action, waits for the user and runs it when chosen', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const onSelect = vi.fn();
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      const api = await renderReady(<Harness />);
      expect(document.querySelector('.toast')).toBeNull();
      act(() => { api.toast('已分享到动态', { label: '立即查看', onSelect }); });
      const toast = document.querySelector('.toast');
      expect(toast).toHaveTextContent('已分享到动态');
      expect(toast).toHaveClass('toast-success');
      await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
      expect(document.querySelector('.toast')).toHaveTextContent('已分享到动态');
      await user.click(within(document.querySelector('.toast') as HTMLElement).getByRole('button', { name: '立即查看' }));
      expect(onSelect).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('toast without an action queues a success notice that leaves on its own', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = await renderReady(<Harness />);
      act(() => { api.toast('已复制'); });
      const toast = document.querySelector('.toast');
      expect(toast).toHaveTextContent('已复制');
      expect(toast).toHaveClass('toast-success');
      expect(within(toast as HTMLElement).queryByRole('button', { name: '已复制' })).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(30000); });
      expect(document.querySelector('.toast')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('backToChat goes to the last conversation route and to the landing while there is none', async () => {
    const api = await renderReady(<Harness path={[{ type: 'navigate', page: 'chat', conversationId: 'c-9' }, { type: 'navigate', page: 'feed' }]} />);
    expect(api.lastChat).toEqual({ page: 'chat', conversationId: 'c-9' });
    act(() => { api.backToChat(); });
    expect(routeNow).toEqual({ page: 'chat', conversationId: 'c-9' });
    cleanup();
    const fresh = await renderReady(<Harness />);
    expect(fresh.lastChat).toBeNull();
    act(() => { fresh.backToChat(); });
    expect(routeNow).toEqual({ page: 'chat' });
  });
});

describe('FALLBACK_ORDER', () => {
  const CANDIDATES = ['chat', 'contacts', 'org', 'device', 'settings'] as const satisfies readonly GuiPageWithoutRequiredParams[];
  const registryOf = () => createRouteRegistry([defineRouteModule({
    id: 'feed',
    pages: Object.fromEntries(CANDIDATES.map((page) => [page, () => <h1>{page}页</h1>])),
  })]);
  const Landing = ({ hidden }: { readonly hidden: readonly GuiPage[] }) => {
    const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'notifications' }));
    return (
      <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
        <AppShell state={state} dispatch={dispatch} registry={registryOf()} hiddenPages={new Set(hidden)} />
      </GuiCapabilitiesProvider>
    );
  };
  const landed = async (hidden: readonly GuiPage[]) => {
    const view = render(<Landing hidden={hidden} />);
    await waitFor(() => expect(document.querySelector('.app-frame')?.getAttribute('data-shell-page')).not.toBe('notifications'));
    const page = view.container.querySelector('.app-frame')?.getAttribute('data-shell-page');
    view.unmount();
    return page;
  };

  it('is chat, contacts, org, device and then settings', async () => {
    expect(await landed([])).toBe('chat');
    expect(await landed(['chat'])).toBe('contacts');
    expect(await landed(['chat', 'contacts'])).toBe('org');
    expect(await landed(['chat', 'contacts', 'org'])).toBe('device');
    expect(await landed(['chat', 'contacts', 'org', 'device'])).toBe('settings');
  });

  it('names settings when nothing is shown, as the last resort', async () => {
    expect(await landed(CANDIDATES)).toBe('settings');
  });

  it('never replaces a route to chat', async () => {
    const Harness = ({ hidden }: { readonly hidden: readonly GuiPage[] }) => {
      const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', page: 'chat' }));
      return (
        <GuiCapabilitiesProvider value={AUTHENTICATED_TEST_CAPABILITIES}>
          <AppShell state={state} dispatch={dispatch} registry={registryOf()} hiddenPages={new Set(hidden)} />
        </GuiCapabilitiesProvider>
      );
    };
    const view = render(<Harness hidden={['chat']} />);
    await screen.findByRole('heading', { level: 1, name: 'chat页' });
    expect(view.container.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('chat');
    view.unmount();
  });
});

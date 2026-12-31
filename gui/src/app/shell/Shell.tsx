/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2, §8; replaces the rail shell):
 * - One shell for every entry (formal, Contract Mock preview, parity): sidebar, main page, object panel, popovers
 *   and modal hosts. Pages, popovers, panels and sidebar slots come only from the route modules; the shell
 *   renders an entry only when a module supplies it, so nothing is faked.
 * - Availability: every module `available` function runs each render in registry order, inside the
 *   organisation domain and account session providers. A hidden page has no entry and a route to it shows the
 *   first available page of `FALLBACK_ORDER` (chat first, settings last), the order the old shell used; the
 *   optional `hiddenPages` prop lets a composition or test add pages. Two rules keep `chat` special in both
 *   directions: a route to `chat` is never replaced, because without a chat port the chat page shows its own
 *   empty state (P1-F8), and it is also where every other unavailable page lands. `available.chat` is only
 *   consulted by `usePageAvailable`, so controls that would open a chat are absent without a chat port.
 * - Signed out, every page except 用户设置 and 设备 shows the login-required page (as before).
 * - `registry` is a composition and test input only: an entry may hand in its own route registry (the contract
 *   tests render the shell with a test module); without it the product registry is used.
 * - The organisation domain provider stays at the shell (P3-F3) unless the composition already provides one;
 *   the rule that decides whether the organisation page is available is the org module's own (`app/routes/org.tsx`),
 *   read from that domain, and the shell names no page of its own here (critic-486 m7, 2026-12-09).
 * - The Agent create gate stays at the shell dispatch: open-agent-create is checked against the served catalog
 *   before it reaches the reducer, and a refusal is one notification.
 * - Phone (≤ 820px), as in the prototype: two screens. The sidebar (the recent-conversation list) is the home
 *   of a chat route without a conversation and without a target, and fills the width; every other page fills the
 *   screen with a 「返回」 to it. A chat route with a `targetUri` is the empty state of a new conversation and is
 *   a screen of its own (P1-F12): counted as the home screen, its content sat in the hidden main area. The home
 *   screen does not wait for a slice to supply the list: the sidebar is the home
 *   while its list area is still empty, because without it a phone would have no ＋, theme or account entry
 *   at all. Hidden sidebars are the one thing the stylesheet must never produce without a home (see
 *   tests/app/compact-layout.test.tsx).
 * - A popover is offered only while the page it is gated on is not hidden (P5, 2026-12-09): the registry's
 *   `popoverGates` names it (`gatedBy`, else the page of the same name), so a module whose `available` hides
 *   `notifications` draws no bell, and one hiding `device` no `devices` popover. The same check holds for the modal
 *   popovers, so a modal opened directly while its gate page is hidden draws nothing.
 * - The shell owns the way back at every width. It is worded as in the prototype: 「返回对话」 on a desktop,
 *   「返回」 on a phone. The sidebar reaches the chat page only through the recent list, so while that list is
 *   still empty the bar is the only way back, on a desktop too. Back targets (P5 R2, P1-F11):
 *     · the chat landing (a chat route naming neither a conversation nor a target) is where every way back
 *       leads and draws no bar at any width;
 *     · another chat route (a conversation, or the empty state of a new one) is a destination: on a desktop it
 *       draws no bar because the sidebar is always there; on a phone it is a screen of its own whose 「返回」
 *       goes to the landing, i.e. the list;
 *     · returning from organisation setup inside group creation reopens the unsubmitted form;
 *     · every other page returns with `shell.backToChat`: the last conversation route the shell recorded, or
 *       the landing when there is none, so a page reached from a conversation returns to that conversation.
 *   A page framed by `ShellPage` draws its own back control in its title row and the stylesheet then hides the
 *   shell's bar for that page. Pages mounted unchanged from the previous GUI have no frame, so until their
 *   slice rebuilds them this bar is what keeps them reachable both ways.
 * - `shell.toast(message, action)` queues one success notice and keeps the action as it was handed over. The toast
 *   host owns the rule that a toast with an action never leaves on its own (`components/ToastHost.tsx`), so the
 *   shell states it a second time nowhere (critic-486 M1).
 * - Avatar drafts are kept in memory only (GUI rework line ruling, 2026-12-08); they vanish on reload and
 *   with the account that uploaded them: the store is new for every session identity the reducer confirms,
 *   so one account's uploaded image id is never handed to the next (critic-486 m4).
 * - `shell.popover` hands the open popover or modal to the modules read-only, so a trigger a module draws (the
 *   organisation pill) can state `aria-expanded`; opening and closing still go through openPopover/closePopover
 *   (GUI rework line ruling, 2026-12-09).
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, type Dispatch, type ReactNode } from 'react';
import { accessRefusal } from '../../client';
import { localUserAddress } from '../../lib/user-address';
import { Button, Dialog, IconButton, type MenuItem } from '../../components/primitives';
import { NotificationsProvider, unavailableNotice } from '../../components/notifications';
import { ObjectOrgPillContext, ShellLayoutContext } from '../../components/shell';
import { ToastHost } from '../../components/ToastHost';
import '../../components/notification.css';
import { AccountProgressPanel, useAccountSettings } from '../../features/account';
import { OrgDialogScreen, OrgDomainProvider, UNWIRED_SOURCE, resolveViewedOrgId, useCurrentInviteOrg, useOrgDomain } from '../../features/org';
import { createInviteLogin, useInviteLogin, type InviteLogin } from './invite-login';
import { canOpenServices, createDaemonProxyApi } from '../../features/settings';
import {
  backToChatRoute,
  INITIAL_SHELL_STATE,
  isShellModal,
  landingRoute,
  pageRoute,
  type ChatRoute,
  type GuiPage,
  type GuiPageWithoutRequiredParams,
  type GuiRoute,
  type ObjectPanelSubject,
  type ShellPopover,
} from '../../state/routes';
import type { AppAction, AppState } from '../../state/types';
import { appReducer } from '../../state/appReducer';
import { useLoginLanding } from './use-login-landing';
import { useGuiCapabilities } from '../capabilities';
import { LoginRequiredPage } from '../LoginRequiredPage';
import { PageAvailabilityProvider } from '../page-availability';
import { popoverRender, ROUTE_REGISTRY, type AvatarDraft, type CompositionInputs, type RouteContext, type RouteModule, type RouteRegistry, type ShellApi } from '../routes';
import { ThemeProvider, useTheme } from '../theme';
import { Sidebar } from './Sidebar';
import { useCompactLayout } from './use-compact-layout';

export interface AppShellProps {
  readonly state: AppState;
  readonly dispatch: Dispatch<AppAction>;
  readonly agentSeed?: CompositionInputs['agentSeed'];
  readonly hiddenPages?: ReadonlySet<GuiPage>;
  readonly registry?: RouteRegistry;
  readonly inviteLogin?: InviteLogin;
}

const PORTS = new WeakMap<object, Map<string, unknown>>();
const LOGIN_FREE_PAGES: readonly GuiPage[] = ['settings', 'device'];
const FALLBACK_ORDER: readonly GuiPageWithoutRequiredParams[] = ['chat', 'contacts', 'org', 'device', 'settings'];

function Slot({ render }: { readonly render: () => ReactNode }) {
  return <>{render()}</>;
}

export function AppShell(props: AppShellProps) {
  return (
    <ThemeProvider>
      <AccountAndDomain {...props} />
    </ThemeProvider>
  );
}

function AccountAndDomain(props: AppShellProps) {
  const { dispatch: hostDispatch } = props;
  const outerDomain = useOrgDomain();
  const capabilities = useGuiCapabilities();
  const methodAccess = capabilities.methodAccess;
  const dispatch = useCallback<Dispatch<AppAction>>((action) => {
    if (action.type === 'open-agent-create') {
      const refusal = accessRefusal(methodAccess, 'agent.create');
      if (refusal) {
        hostDispatch({ type: 'push-notice', ...unavailableNotice('创建 Agent', refusal) });
        return;
      }
    }
    hostDispatch(action);
  }, [hostDispatch, methodAccess]);
  const account = useAccountSettings(capabilities.account, (input) => dispatch({ type: 'push-notice', ...input }));
  const accountStatus = account.snapshot.account;
  const authenticated = accountStatus.status === 'authenticated';
  const sessionIdentity = accountStatus.status === 'authenticated' ? accountStatus.owner ?? ''
    : accountStatus.status === 'unauthenticated' || account.logoutState?.status === 'logged-out' ? null : undefined;
  useLayoutEffect(() => {
    const drafts = capabilities.chatDrafts;
    if (drafts?.store.verifyOnResume && sessionIdentity !== null) {
      drafts.store.confirmOwner(methodAccess?.('onboarding.status').available ? localUserAddress(sessionIdentity) : undefined);
    } else if (drafts && (sessionIdentity === null || (sessionIdentity && sessionIdentity !== drafts.owner))) {
      drafts.store.retire(true);
    }
    if (sessionIdentity !== undefined) dispatch({ type: 'session-identity', identity: sessionIdentity });
  }, [sessionIdentity, dispatch, capabilities.chatDrafts, methodAccess]);
  const orgSource = capabilities.orgSource ?? UNWIRED_SOURCE;
  const body = (
    <ShellBody
      {...props}
      dispatch={dispatch}
      account={account}
      authenticated={authenticated}
      loginConfirmed={accountStatus.status === 'unauthenticated'
        || (accountStatus.status === 'failed' && (accountStatus.loginEnding === 'start-failed'
          || accountStatus.loginEnding === 'denied' || accountStatus.loginEnding === 'expired'))}
      onRefreshAccount={() => void account.run('read')}
    />
  );
  return (
    <NotificationsProvider dispatch={dispatch}>
      {outerDomain.provided ? body : (
        <OrgDomainProvider
          source={authenticated ? orgSource : UNWIRED_SOURCE}
          externalSnapshot={authenticated ? orgSource.initial : UNWIRED_SOURCE.initial}
        >
          {body}
        </OrgDomainProvider>
      )}
    </NotificationsProvider>
  );
}

interface ShellBodyProps extends AppShellProps {
  readonly account: ReturnType<typeof useAccountSettings>;
  readonly authenticated: boolean;
  readonly loginConfirmed: boolean;
  readonly onRefreshAccount: () => void;
}

function ShellBody({
  agentSeed,
  hiddenPages: composedHidden,
  registry = ROUTE_REGISTRY,
  state: hostState,
  dispatch: hostDispatch,
  account,
  authenticated,
  loginConfirmed,
  onRefreshAccount,
  inviteLogin,
}: ShellBodyProps) {
  const capabilities = useGuiCapabilities();
  const theme = useTheme();
  const compact = useCompactLayout();
  const portsOf = useCallback((module: RouteModule): unknown => {
    let box = PORTS.get(capabilities);
    if (!box) {
      box = new Map();
      PORTS.set(capabilities, box);
    }
    let ports = box.get(module.id);
    if (ports === undefined && module.createPorts && capabilities.client && capabilities.methodAccess) {
      ports = module.createPorts({ client: capabilities.client, methodAccess: capabilities.methodAccess });
      box.set(module.id, ports);
    }
    return ports;
  }, [capabilities]);
  const methodAccess = capabilities.methodAccess;
  const canCall = useCallback(
    (method: string) => methodAccess !== undefined && accessRefusal(methodAccess, method) === null,
    [methodAccess],
  );
  const composition = useMemo<CompositionInputs>(
    () => ({ agentSeed }),
    [agentSeed],
  );

  const hidden = new Set<GuiPage>(composedHidden ?? []);
  for (const module of Object.values(registry.modules)) {
    for (const [page, available] of Object.entries(module.available ?? {})) {
      if (!available) continue;
      const shown = available({ capabilities, ports: portsOf(module), authenticated, canCall, composition });
      if (!shown) hidden.add(page as GuiPage);
    }
  }
  const can = (page: GuiPage) => registry.pages[page] !== undefined && !hidden.has(page);

  const org = useOrgDomain();
  const selected = hostState.shell?.currentOrgId ?? null;
  const viewed = resolveViewedOrgId(selected, org.snapshot);
  const space = org.snapshot.orgs?.find(row => row.id === viewed)?.spaceId;
  const previous = useRef({ selected, viewed, space, generation: 0 });
  const last = previous.current;
  const replaced = org.snapshot.status === 'ready' && last.selected === selected && last.viewed !== null
    && (last.viewed !== viewed || last.space !== space);
  const generation = last.generation + Number(replaced);
  const reset = replaced ? { type: 'shell-current-org', orgId: selected === viewed ? selected : null, scopeChanged: true } as const : null;
  const committedState = reset ? appReducer(hostState, reset) : hostState;
  useLayoutEffect(() => {
    if (org.snapshot.status !== 'ready') return;
    previous.current = { selected: committedState.shell?.currentOrgId ?? null, viewed, space, generation };
    if (reset) hostDispatch(reset);
  }, [org.snapshot.status, committedState.shell?.currentOrgId, viewed, space, generation, reset, hostDispatch]);
  const committedRoute: GuiRoute = committedState.route ?? landingRoute(committedState.page);
  const fallbackPage: GuiPage = FALLBACK_ORDER.find(can) ?? 'settings';
  const route: GuiRoute = committedRoute.page === 'chat' || can(committedRoute.page) ? committedRoute : pageRoute(fallbackPage);
  const state: AppState = route === committedRoute ? committedState : { ...committedState, page: route.page, route };
  const shellState = committedState.shell ?? INITIAL_SHELL_STATE;
  const scope = useMemo(() => ({ active: true }), [committedState.sessionIdentity, shellState.currentOrgId, generation]);
  useLayoutEffect(() => {
    scope.active = true;
    return () => { scope.active = false; };
  }, [scope]);
  const dispatch = useCallback<Dispatch<AppAction>>((action) => {
    if (scope.active) hostDispatch(action);
  }, [scope, hostDispatch]);

  const drafts = useMemo(() => new Map<string, AvatarDraft>(), [committedState.sessionIdentity]);
  const feedAvailable = can('feed');
  const navigate = useCallback((next: GuiRoute) => {
    if (next.page === 'feed' && !feedAvailable) {
      dispatch({ type: 'push-notice', ...unavailableNotice('动态') });
      return;
    }
    dispatch({ type: 'navigate', ...next });
  }, [dispatch, feedAvailable]);
  useLoginLanding(account, capabilities, route, can('chat'), navigate);
  const openPopover = useCallback((popover: ShellPopover | null) => dispatch({ type: 'shell-popover', popover }), [dispatch]);
  const closePopover = useCallback(() => dispatch({ type: 'shell-popover', popover: null }), [dispatch]);
  const moveChat = useCallback((next: ChatRoute) => dispatch({ type: 'move-chat', route: next }), [dispatch]);
  const openPanel = useCallback((subject: ObjectPanelSubject | null) => dispatch({ type: 'shell-panel', subject }), [dispatch]);
  const notify = useCallback((input: Parameters<ShellApi['notify']>[0]) => dispatch({ type: 'push-notice', ...input }), [dispatch]);

  const lookupScope = JSON.stringify([viewed, space, generation]);
  const lookupMemory = useMemo(() => ({ scopeKey: lookupScope }), [lookupScope, scope, capabilities.chatSession?.actor,
    capabilities.chatSession?.generation, capabilities.account]);
  const shell = useMemo<ShellApi>(() => ({
    route,
    navigate,
    moveChat,
    backToChat: () => navigate(backToChatRoute(shellState.lastChat)),
    lastChat: shellState.lastChat,
    lookupMemory,
    openPanel,
    openPopover: (popover) => openPopover(popover),
    closePopover,
    popover: shellState.popover,
    compact,
    notify,
    toast: (message, action) => notify({ tone: 'success', text: message, action }),
    avatarDraft: {
      get: (key) => drafts.get(key),
      set: (key, draft) => { drafts.set(key, draft); },
      clear: (key) => { drafts.delete(key); },
    },
    currentOrgId: shellState.currentOrgId,
    setCurrentOrgId: (orgId) => dispatch({ type: 'shell-current-org', orgId }),
    ...(capabilities.beginTransition ? { beginTransition: capabilities.beginTransition } : {}),
  }), [route, navigate, moveChat, lookupMemory, shellState.lastChat, shellState.currentOrgId, shellState.popover, openPanel, openPopover, closePopover, compact, notify, dispatch, capabilities.beginTransition, drafts]);

  const contextFor = (module: RouteModule): RouteContext => ({
    shell,
    capabilities,
    ports: portsOf(module),
    canCall,
    authenticated,
    state,
    dispatch,
    composition,
  });
  const owner = <K extends string>(table: Readonly<Partial<Record<K, RouteModule['id']>>> | undefined, key: K) => {
    const id = table?.[key];
    return id ? registry.modules[id] : undefined;
  };

  const sidebarSlot = <K extends keyof NonNullable<RouteModule['sidebar']>>(name: K) => {
    const module = owner(registry.sidebar as Readonly<Partial<Record<K, RouteModule['id']>>>, name);
    const fn = module?.sidebar?.[name];
    return module && fn ? { module, fn } : null;
  };
  const value = <T,>(name: 'accountOrgLine' | 'accountIdentity' | 'notificationsUnread' | 'pairingUnread' | 'feedUnread' | 'deviceLabel', fallback: T): T => {
    const slot = sidebarSlot(name);
    return slot ? (slot.fn as (ctx: RouteContext) => T)(contextFor(slot.module)) : fallback;
  };
  const node = (name: 'mobeCard' | 'recents' | 'orgPill'): ReactNode => {
    const slot = sidebarSlot(name);
    if (!slot) return null;
    const render = slot.fn as (ctx: RouteContext) => ReactNode;
    return <Slot render={() => render(contextFor(slot.module))} />;
  };

  const accountOrgLine = value<string | null>('accountOrgLine', null);
  const identity = value<ReturnType<NonNullable<NonNullable<RouteModule['sidebar']>['accountIdentity']>>>('accountIdentity', null);
  const ordinaryUnread = value<number | boolean>('notificationsUnread', 0);
  const pairingUnread = value<boolean>('pairingUnread', false);
  const notificationsUnread = pairingUnread && can('device') ? Number(ordinaryUnread) + 1 : ordinaryUnread;
  const feedUnread = value<number | boolean>('feedUnread', 0);
  const deviceLabel = value<string | null>('deviceLabel', null);

  const hiddenKey = [...hidden].sort().join(',');
  const localInviteLogin = useMemo(createInviteLogin, []);
  const invitation = useInviteLogin(inviteLogin ?? localInviteLogin, account, committedRoute.page,
    capabilities.orgSource !== undefined && capabilities.orgSource !== UNWIRED_SOURCE && org.refusal('joinByLink') === null, notify);
  const hasPopover = useCallback(
    (popover: ShellPopover) => {
      if (registry.popovers[popover] === undefined) return false;
      const gate = registry.popoverGates[popover];
      return gate === undefined || !hiddenKey.split(',').includes(gate);
    },
    [registry, hiddenKey],
  );
  const renderPopover = (popover: ShellPopover): ReactNode => {
    const module = owner(registry.popovers, popover);
    const slot = module?.popovers?.[popover];
    if (!module || !slot) return null;
    const render = popoverRender(slot);
    return <Slot key={popover} render={() => render(contextFor(module))} />;
  };

  const go = (next: GuiRoute) => () => {
    closePopover();
    navigate(next);
  };
  const inviteOrg = useCurrentInviteOrg(shellState.currentOrgId);
  const plusItems: MenuItem[] = [
    ...(can('agent-create') ? [{ id: 'agent-create', label: '创建 Agent', icon: 'robot' as const, onSelect: go({ page: 'agent-create' }) }] : []),
    ...(can('group-new') ? [{ id: 'group-new', label: '新建群聊', icon: 'users' as const, onSelect: go({ page: 'group-new' }) }] : []),
    ...(authenticated && can('org') && inviteOrg ? [{
      id: 'invite', label: '邀请成员', detail: inviteOrg.name, icon: 'link' as const, separatorBefore: true,
      onSelect: go({ page: 'org', tab: 'invites' }),
    }] : []),
  ];

  const panelSubject = shellState.panel;
  const panelModule = panelSubject ? owner(registry.panels, panelSubject.kind) : undefined;
  const panelRender = panelSubject && panelModule ? panelModule.panels?.[panelSubject.kind] : undefined;
  const panel = panelSubject && panelModule && panelRender
    ? <Slot render={() => panelRender({ ...contextFor(panelModule), subject: panelSubject })} />
    : null;

  const pillModule = registry.objectOrgPill ? registry.modules[registry.objectOrgPill] : undefined;
  const pillRender = useMemo(() => {
    const render = pillModule?.objectOrgPill;
    if (!pillModule || !render) return null;
    return (subject: ObjectPanelSubject) => <Slot render={() => render({ ...contextFor(pillModule), subject })} />;
  }, [pillModule, capabilities, route, state, shellState, authenticated, agentSeed, dispatch, shell, canCall]);

  const session = account.snapshot.account;
  const accountOwner = session.status === 'authenticated' && !session.loginExpired ? session.owner?.trim() || null : null;
  const accountName = session.status === 'authenticated' && accountOwner ? session.username?.trim() || accountOwner : null;
  const modal = invitation.owner !== null
    ? <OrgDialogScreen initialMode="join" accountName={accountName} accountOwner={invitation.owner}
        deviceReady={account.snapshot.device.status === 'ready'}
        held={{ ask: invitation.asking, markShown: invitation.markShown, take: invitation.take }} shell={{ ...shell, closePopover: invitation.close }} />
    : invitation.unavailable
      ? <Dialog open title="登录后加入组织" onClose={invitation.close}>
          <p role="status">暂时无法加入组织。</p>
          <Button variant="text" onClick={invitation.close}>取消</Button>
        </Dialog>
    : invitation.waitingForDevice
      ? <Dialog open title="登录后加入组织" closeLabel="关闭" onClose={invitation.close}
          actions={[
            { label: '取消加入', onClick: invitation.close },
            { label: '重新读取设备状态', variant: 'primary', onClick: () => void account.run('read') },
          ]}>
          <p role="status">
            {account.snapshot.device.status === 'unknown' || account.snapshot.device.status === 'unavailable'
              ? '账号已登录，当前设备状态尚未确认。'
              : '账号已登录，当前设备尚未就绪。'}
            尚未提交加入申请。请检查设备状态后重试。
          </p>
        </Dialog>
    : invitation.authorizing
      ? <Dialog open title="登录后加入组织" closeLabel="关闭" onClose={() => void invitation.cancel()}>
          <AccountProgressPanel progress={account.progress} active authorizing confirming={invitation.confirming}
            cancelLabel="取消登录"
            onCancel={() => void invitation.cancel()}
            {...(capabilities.account.openAuthorization ? { onOpenAuthorization: capabilities.account.openAuthorization } : {})} />
          <Button variant="text" onClick={() => void invitation.cancel(true)}>更换邀请</Button>
        </Dialog>
      : shellState.popover && isShellModal(shellState.popover) && hasPopover(shellState.popover)
        ? renderPopover(shellState.popover) : null;
  const anchoredPopover = shellState.popover && !isShellModal(shellState.popover) ? shellState.popover : null;

  useEffect(() => {
    if (!hasPopover('search')) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'k' || !(event.metaKey || event.ctrlKey)) return;
      event.preventDefault();
      openPopover('search');
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [hasPopover, openPopover]);

  const daemonProxy = useMemo(
    () => (capabilities.client && capabilities.methodAccess
      ? createDaemonProxyApi({ client: capabilities.client, methodAccess: capabilities.methodAccess })
      : undefined),
    [capabilities.client, capabilities.methodAccess],
  );
  const pageModule = owner(registry.pages, route.page);
  const pageRender = pageModule?.pages[route.page] as ((ctx: RouteContext & { route: GuiRoute }) => ReactNode) | undefined;
  const loginRequired = !authenticated && !LOGIN_FREE_PAGES.includes(route.page);
  const pageKey = route.page === 'chat' ? JSON.stringify([route.page, shellState.currentOrgId, generation]) : route.page;
  const page = loginRequired
    ? <LoginRequiredPage key={route.page} page={route.page} confirmed={loginConfirmed}
        onLogin={() => navigate({ page: 'settings' })} onRefresh={onRefreshAccount}
        daemonProxy={daemonProxy} onInvite={inviteLogin && invitation.mayStart ? invitation.start : undefined} />
    : pageModule && pageRender ? <Slot key={pageKey} render={() => pageRender({ ...contextFor(pageModule), route })} /> : null;

  const chatLanding = route.page === 'chat' && !route.conversationId && !route.targetUri;
  const home = compact && chatLanding;
  const welcomeHome = home && loginRequired;
  const onChatRoute = route.page === 'chat' && !chatLanding;
  const groupReturn = route.page === 'org' && shellState.returnToGroupForm && can('group-new');
  const back = chatLanding || (onChatRoute && !compact) ? null
    : onChatRoute ? () => navigate({ page: 'chat' })
    : groupReturn ? () => navigate({ page: 'group-new' })
    : shell.backToChat;
  const backLabel = groupReturn ? '返回建群' : compact ? '返回' : '返回对话';
  const frameClass = [
    'app-frame',
    shellState.sidebarCollapsed && !compact ? 'app-frame--collapsed' : '',
    panel ? 'app-frame--panel' : '',
    home ? 'app-frame--home' : '',
  ].filter(Boolean).join(' ');

  return (
    <PageAvailabilityProvider hiddenPages={hidden}>
      <ShellLayoutContext.Provider value={{ compact, back, backLabel }}>
        <ObjectOrgPillContext.Provider value={pillRender}>
          <div className={frameClass} data-shell-page={route.page}>
            <a className="skip-link" href="#main-content">跳到主要内容</a>
            <Sidebar
              collapsed={shellState.sidebarCollapsed && !compact}
              collapsible={!compact}
              onToggleCollapsed={() => dispatch({ type: 'shell-sidebar-collapsed', collapsed: !shellState.sidebarCollapsed })}
              theme={theme.resolved}
              onToggleTheme={theme.toggle}
              popover={anchoredPopover}
              onPopover={openPopover}
              hasPopover={(popover) => !isShellModal(popover) && hasPopover(popover)}
              renderPopover={renderPopover}
              notificationsUnread={notificationsUnread}
              showBellInToolbar={shellState.sidebarCollapsed && !compact}
              plusItems={plusItems}
              mobeCard={welcomeHome ? null : node('mobeCard')}
              orgPill={welcomeHome ? null : node('orgPill')}
              recents={welcomeHome ? page : node('recents')}
              account={{
                name: identity?.name ?? '我的账号',
                image: identity?.image ?? null,
                look: identity?.look ?? null,
                orgLine: accountOrgLine,
                onSettings: go({ page: 'settings' }),
                onContacts: can('contacts') ? go({ page: 'contacts' }) : undefined,
                onLogout: authenticated && account.hasLogout && hasPopover('logout-confirm') ? () => openPopover('logout-confirm') : undefined,
              }}
              feed={{ shown: can('feed'), current: route.page === 'feed', unread: feedUnread, onOpen: go({ page: 'feed' }) }}
              services={can('device') && authenticated && canOpenServices(canCall) ? {
                current: route.page === 'device' && route.section === 'services',
                onOpen: go({ page: 'device', section: 'services' }),
              } : undefined}
              device={{ shown: can('device'), label: deviceLabel, current: route.page === 'device' && route.section !== 'services', onOpen: go({ page: 'device' }) }}
            />
            <main className="app-main" id="main-content" tabIndex={-1}>
              {back ? (
                <div className="app-back-bar">
                  <IconButton icon="arrow-left" label={backLabel} onClick={back} />
                </div>
              ) : null}
              {welcomeHome ? null : page}
            </main>
            {panel ? <div className="app-panel">{panel}</div> : null}
            <ToastHost notices={committedState.notices} dispatch={dispatch} />
          </div>
          {modal}

        </ObjectOrgPillContext.Provider>
      </ShellLayoutContext.Provider>
    </PageAvailabilityProvider>
  );
}

/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1, issue #1520):
 * - Pins the sidebar identity slot as the `agent.list` row marked `main` (name, opening its conversation, unread
 *   from the shared directory, retryable read errors), recents leaving that Agent out, and the main Agent's
 *   conversation: harness prompt, local contact quick action that never sends, and ordinary messages.
 * - The send API keeps an unsettled operation key in sessionStorage; it is cleared before each test so the
 *   other-Agent negative control does not depend on test order.
 * - jsdom evidence with injected ports only; proves neither a real daemon nor the Contract Mock runtime.
 */
import { useLoginLanding } from '../../../src/app/shell/use-login-landing';
import { useAccountSettings, type AccountActions, type AccountSnapshot, type LoginLanding } from '../../../src/features/account';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { GuiCapabilitiesProvider, createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { PageAvailabilityProvider } from '../../../src/app/page-availability';
import type { AgentDirectoryRow } from '../../../src/features/agents';
import { ChatView, ConnectedRecents, MobeCard, useChatController, type ConversationPorts, type ChatControllerInput } from '../../../src/features/chat';
import { createChatSendApi, type MessageReadApi } from '../../../src/features/chat-channels';
import type { GuiRoute } from '../../../src/state/routes';
type ChatRoute = ChatControllerInput['route'];
import { renderWithNotifications } from '../../support/notify-harness';

const OWNER = 'user:owner';
const MAIN = 'agent:owner:node:mobe';
const MAIN_ID = 'a.mainaaaaaaaaaaaaaaaaaaaaaa';
const WORKER = 'agent:owner:node:worker';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const DOC_MAIN = 'c.mmmmmmmmmmmmmmmmmmmmmmmmmm';
const DOC_WORKER = 'c.wwwwwwwwwwwwwwwwwwwwwwwwww';
const NOW = Date.now();

type Row = AgentDirectoryRow & { readonly main?: boolean };

function row(uri: string, agentId: string, displayName: string, extra: Partial<Row> = {}): Row {
  return {
    actor: uri.split(':').at(-1)!, agentId, uri, displayName, owner: 'owner', host: 'node', provider: null, model: null,
    harness: null, preferredHarness: null, capabilities: [], runState: { runtime: 'offline' }, cwd: null,
    homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null, lastActiveAtMs: null, ...extra,
  };
}

beforeEach(() => { sessionStorage.clear(); });

const mainRow = (extra: Partial<Row> = {}) => row(MAIN, MAIN_ID, 'mobe', { main: true, ...extra });
const workerRow = row(WORKER, WORKER_ID, 'Worker', { harness: 'codex' });

type Cell = { readonly members: { ref: string; role: string }[]; readonly params: Record<string, unknown> };
const NO_KIND: Cell = { members: [{ ref: MAIN, role: 'harness' }], params: {} };

function setup(list: () => Promise<readonly Row[]>, fresh: { readonly deliverable: boolean } | null = null, cell: () => Promise<Cell> = async () => NO_KIND) {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [
        ...(fresh ? [] : [{ documentId: DOC_MAIN, conversationId: 'dc.main', peer: MAIN, lastMessageAtMs: NOW - 1_000 }]),
        { documentId: DOC_WORKER, conversationId: 'dc.worker', peer: WORKER, lastMessageAtMs: NOW - 60_000 },
      ],
      groups: [],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const conversationOf = (to: string) => to === MAIN ? 'dc.main' : 'dc.worker';
  const send = vi.fn(async (params: { idempotencyKey: string; to: readonly string[] }) => ({
    ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId: conversationOf(params.to[0]),
    deliveries: [{ target: params.to[0], messageId: 'mine', conversationId: conversationOf(params.to[0]) }],
  }));
  const agentsList = vi.fn(list);
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async kind => kind === 'agent' ? [
      { targetKind: 'agent', targetUri: MAIN, actor: MAIN, deliverable: fresh?.deliverable ?? true, agentId: MAIN_ID, displayName: 'mobe' },
      { targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true, agentId: WORKER_ID, displayName: 'Worker' },
    ] : [],
    chatSession: { actor: OWNER, generation: 'one' },
    chatSend: createChatSendApi({ send: send as never, keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }) }),
    agents: { list: agentsList, cellGet: vi.fn(async () => ({ ok: true as const, snapshot: null,
      cell: { cellId: 'c.example000000000000000003', revision: 1, ...(await cell()) } })) as never },
  };
  return { capabilities, send, agentsList };
}

const unreadPorts = (count: number): Pick<ConversationPorts, 'avatar' | 'unread'> => ({
  avatar: {},
  unread: async () => [{ conversationId: DOC_MAIN, unreadCount: count, lastReadMessageId: null, preview: null }],
});

function Chat({ capabilities, route, navigate }: { capabilities: GuiCapabilities; route: ChatRoute; navigate: (route: GuiRoute) => void }) {
  const chat = useChatController({ capabilities, route, navigate });
  return <ChatView {...chat} />;
}

type Hidden = NonNullable<Parameters<typeof PageAvailabilityProvider>[0]['hiddenPages']>;

function renderChat(capabilities: GuiCapabilities, route: ChatRoute, hidden: Hidden = new Set()) {
  const navigate = vi.fn();
  renderWithNotifications(<PageAvailabilityProvider hiddenPages={hidden}>
    <GuiCapabilitiesProvider value={capabilities}><Chat capabilities={capabilities} route={route} navigate={navigate} /></GuiCapabilitiesProvider>
  </PageAvailabilityProvider>);
  return navigate;
}

describe('one desktop login in the original view', () => {
  const signedOut: AccountSnapshot = { account: { status: 'unauthenticated' }, device: { status: 'not-ready' } };
  const ready: AccountSnapshot = { account: { status: 'authenticated', owner: 'owner' }, device: { status: 'ready' } };
  const list = async () => [workerRow, mainRow({ displayName: '改名后' })];

  function windowSession(initial = signedOut, read: () => Promise<readonly Row[]> = list) {
    const landing: LoginLanding = { current: null };
    let snapshot = initial;
    let resolveLogin!: (value: AccountSnapshot['account']) => void;
    const login = vi.fn(() => new Promise<AccountSnapshot['account']>(resolve => { resolveLogin = resolve; }));
    const { capabilities, send } = setup(read);
    const navigate = vi.fn();
    const initializeDevice = vi.fn(async () => { snapshot = ready; return ready.device; });
    const actions: AccountActions = {
      getAccountState: async () => snapshot,
      authenticateAccount: login,
      cancelAccount: async () => ({ ok: true, cancelled: true }),
      logoutAccount: async () => ({ status: 'logged-out', snapshot: signedOut }),
      initializeDevice,
      openAuthorization: async () => ({ ok: true, opened: true }),
    };
    let account!: ReturnType<typeof useAccountSettings>;
    let route: GuiRoute = { page: 'settings' };
    let current = { ...capabilities, account: actions };
    let available = true;
    function Probe() {
      account = useAccountSettings(actions);
      useLoginLanding(account, current, route, available, navigate);
      return <MobeCard navigate={navigate} />;
    }
    const tree = () => <GuiCapabilitiesProvider key={current.chatSession?.generation} value={current} landing={landing}>
      <Probe />
    </GuiCapabilitiesProvider>;
    const view = render(tree());
    const settled = () => waitFor(() => expect(account.statusLoaded && account.busy === null).toBe(true));
    return {
      landing, navigate, login, initializeDevice, send, settled,
      start: async () => {
        await settled();
        act(() => { void account.run('login'); });
        expect(login).toHaveBeenCalledTimes(1);
      },
      finish: async (next = ready) => {
        snapshot = next;
        await act(async () => resolveLogin(next.account));
      },
      refresh: async (next: AccountSnapshot) => {
        snapshot = next;
        await act(async () => { await account.run('read'); });
      },
      retry: async () => act(async () => { await account.run('device'); }),
      cancel: async () => act(async () => { await account.cancel(); }),
      logout: async () => act(async () => { await account.logout(); }),
      leave: () => { route = { page: 'chat' }; view.rerender(tree()); },
      hideChat: () => { available = false; view.rerender(tree()); },
      connect: async (next: AccountSnapshot, actor = OWNER, generation = 'next') => {
        snapshot = next;
        current = { ...current, chatSession: { actor, generation } };
        view.rerender(tree());
        await settled();
      },
    };
  }

  it('uses the new connection after remount, once, without replaying an operation', async () => {
    const view = windowSession();
    await view.start();
    await view.connect(ready);
    await waitFor(() => expect(view.navigate.mock.calls).toEqual([[{ page: 'chat', targetUri: MAIN }]]));
    await view.finish(signedOut);
    await view.refresh(ready);
    expect(view.landing.current).toBeNull();
    expect(view.navigate).toHaveBeenCalledTimes(1);
    expect(view.login).toHaveBeenCalledTimes(1);
    expect(view.initializeDevice).not.toHaveBeenCalled();
    expect(view.send).not.toHaveBeenCalled();
  });

  it('waits through an unknown receipt and device failure until explicit retry', async () => {
    const view = windowSession();
    await view.start();
    await view.finish({ ...signedOut, account: { status: 'unknown', message: '核对中' } });
    await view.refresh({ ...ready, device: { status: 'failed', message: '准备失败' } });
    expect(view.navigate).not.toHaveBeenCalled();
    expect(view.initializeDevice).not.toHaveBeenCalled();
    await view.retry();
    await waitFor(() => expect(view.navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: MAIN }));
    expect(view.initializeDevice).toHaveBeenCalledTimes(1);
  });

  it('waits for the marked row and follows the sidebar retry', async () => {
    let rows: readonly Row[] = [workerRow];
    const view = windowSession(signedOut, async () => rows);
    await view.start();
    await view.finish();
    const retry = await screen.findByRole('button', { name: '重新读取' });
    expect(view.navigate).not.toHaveBeenCalled();
    rows = await list();
    fireEvent.click(retry);
    await waitFor(() => expect(view.navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: MAIN }));
  });

  it('does not leave settings on a cold authenticated start or reconnect', async () => {
    const view = windowSession(ready);
    await view.settled();
    await view.connect(ready);
    await screen.findByRole('button', { name: '和 改名后 对话' });
    expect(view.navigate).not.toHaveBeenCalled();
  });

  it.each(['cancel', 'leave', 'logout', 'switch', 'unavailable', 'wrong actor'])('does not redirect on %s', async action => {
    const view = windowSession();
    await view.start();
    if (action === 'cancel') await view.cancel();
    if (action === 'leave') view.leave();
    if (action === 'unavailable') view.hideChat();
    if (action === 'wrong actor') await view.connect(ready, 'user:someone-else');
    if (action === 'logout' || action === 'switch') {
      await view.finish({ ...ready, device: { status: 'not-ready' } });
      if (action === 'logout') await view.logout();
      else await view.connect({ ...ready, account: { status: 'authenticated', owner: 'other' } }, 'user:other');
    } else await view.finish();
    await view.refresh(ready);
    await screen.findByRole('button', { name: '和 改名后 对话' });
    expect(view.navigate).not.toHaveBeenCalled();
  });
});

describe('main Agent identity slot', () => {
  it('shows the marked Agent under its current name and opens its conversation directly', async () => {
    const { capabilities } = setup(async () => [workerRow, mainRow({ displayName: '小助手', preferredHarness: 'codex' })]);
    const navigate = vi.fn();
    renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}><MobeCard navigate={navigate} /></GuiCapabilitiesProvider>);
    const card = await screen.findByRole('button', { name: '和 小助手 对话' });
    expect(within(card).getByText('小助手')).toBeVisible();
    fireEvent.click(card);
    expect(navigate.mock.calls).toEqual([[{ page: 'chat', targetUri: MAIN }]]);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('选择接收人')).toBeNull();
  });

  it('does not pick an Agent by the name mobe', async () => {
    const { capabilities } = setup(async () => [row(WORKER, WORKER_ID, 'mobe', { harness: 'codex' })]);
    renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}><MobeCard navigate={vi.fn()} /></GuiCapabilitiesProvider>);
    expect(await screen.findByRole('alert')).toHaveTextContent('还没有读到主 Agent');
    expect(screen.queryByRole('button', { name: /对话/ })).toBeNull();
  });

  it('shows a retryable read error, never a stand-in, and recovers on retry', async () => {
    let fail = true;
    const { capabilities, agentsList } = setup(async () => {
      if (fail) throw new Error('daemon unavailable');
      return [mainRow()];
    });
    renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}><MobeCard navigate={vi.fn()} /></GuiCapabilitiesProvider>);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('主 Agent 读取失败');
    expect(screen.queryByText(/未配置/)).toBeNull();
    expect(screen.queryByRole('button', { name: /对话/ })).toBeNull();
    fail = false;
    fireEvent.click(within(alert).getByRole('button', { name: '重新读取' }));
    expect(await screen.findByRole('button', { name: '和 mobe 对话' })).toBeVisible();
    expect(agentsList.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('reads the main Agent again after a relogin on the same connection', async () => {
    let rows: readonly Row[] = [mainRow()];
    const { capabilities } = setup(async () => rows);
    const card = (value: GuiCapabilities) => <GuiCapabilitiesProvider value={value}><MobeCard navigate={vi.fn()} /></GuiCapabilitiesProvider>;
    const { rerender } = renderWithNotifications(card(capabilities));
    await screen.findByRole('button', { name: '和 mobe 对话' });
    rows = [mainRow({ agentId: 'a.otheraaaaaaaaaaaaaaaaaaaaa', displayName: '另一个' })];
    rerender(card({ ...capabilities, chatSession: { actor: OWNER, generation: 'two' } }));
    expect(await screen.findByRole('button', { name: '和 另一个 对话' })).toBeVisible();
  });

  it('carries the main conversation unread count and leaves it out of recents', async () => {
    const { capabilities } = setup(async () => [mainRow(), workerRow]);
    const ports = unreadPorts(4);
    renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}>
      <MobeCard navigate={vi.fn()} ports={ports} route={{ page: 'chat', conversationId: DOC_MAIN }} />
      <ConnectedRecents capabilities={capabilities} ports={ports} selectedId={null} onOpen={vi.fn()} />
    </GuiCapabilitiesProvider>);
    const card = await screen.findByRole('button', { name: '和 mobe 对话，4 条未读' });
    expect(card).toHaveAttribute('aria-current', 'true');
    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByText('Worker')).toBeVisible();
    await waitFor(() => expect(nav.querySelector(`[data-object-id="${MAIN}"]`)).toBeNull());
    expect(within(nav).queryByText('mobe')).toBeNull();
  });

  it('shows an empty recent list when only the main Agent has conversations', async () => {
    const { capabilities } = setup(async () => [mainRow()]);
    const only = { ...capabilities, messageRead: { ...capabilities.messageRead!, conversations: async () => ({
      entries: [{ documentId: DOC_MAIN, conversationId: 'dc.main', peer: MAIN, lastMessageAtMs: NOW }],
      groups: [], nextCursor: null, recordAvailable: true,
    }) } } as GuiCapabilities;
    renderWithNotifications(<GuiCapabilitiesProvider value={only}>
      <MobeCard navigate={vi.fn()} />
      <ConnectedRecents capabilities={only} selectedId={null} onOpen={vi.fn()} />
    </GuiCapabilitiesProvider>);
    await screen.findByRole('button', { name: '和 mobe 对话' });
    expect(await screen.findByText('还没有对话')).toBeVisible();
  });
});

describe('main Agent conversation', () => {
  it('asks for a harness by the Agent name and links to its run settings, keeping the draft', async () => {
    const { capabilities, send } = setup(async () => [mainRow({ displayName: '小助手' })]);
    const navigate = renderChat(capabilities, { conversationId: DOC_MAIN });
    const prompt = await screen.findByRole('button', { name: '给小助手选一个 harness' });
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '先存着' } });
    fireEvent.click(prompt);
    expect(navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: MAIN_ID, tab: 'run' });
    expect(input).toHaveValue('先存着');
    expect(send).not.toHaveBeenCalled();
  });

  it('spaces a Latin default name in the harness prompt', async () => {
    const first = setup(async () => [mainRow()]);
    renderChat(first.capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '给 mobe 选一个 harness' })).toBeVisible();
  });

  it('shows no harness prompt when the main Agent has one', async () => {
    const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '新建群聊' })).toBeVisible();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
  });

  it('turns contact text into the local picker and never sends it to the main Agent', async () => {
    const { capabilities, send } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    const input = await screen.findByRole('textbox', { name: '发消息' });
    await screen.findByRole('button', { name: '新建群聊' });
    fireEvent.change(input, { target: { value: '告诉小林：明天十点见' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: '给联系人发消息' })).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: '返回修改' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(input).toHaveValue('告诉小林：明天十点见');
    expect(send).not.toHaveBeenCalled();
  });

  it('sends other text to the main Agent', async () => {
    const { capabilities, send } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    const input = await screen.findByRole('textbox', { name: '发消息' });
    await screen.findByRole('button', { name: '新建群聊' });
    fireEvent.change(input, { target: { value: '还书和买菜排个顺序' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [MAIN], message: '还书和买菜排个顺序' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('leaves another Agent conversation untouched', async () => {
    const { capabilities, send } = setup(async () => [mainRow(), workerRow]);
    renderChat(capabilities, { conversationId: DOC_WORKER });
    const input = await screen.findByRole('textbox', { name: '发消息' });
    await screen.findByRole('heading', { name: 'Worker' });
    await waitFor(() => expect(document.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'ready'));
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
    expect(screen.queryByRole('button', { name: '给联系人发消息' })).toBeNull();
    fireEvent.change(input, { target: { value: '告诉小林：明天十点见' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [WORKER], message: '告诉小林：明天十点见' });
  });

  it('offers group creation as a quick action', async () => {
    const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    const navigate = renderChat(capabilities, { conversationId: DOC_MAIN });
    fireEvent.click(await screen.findByRole('button', { name: '新建群聊' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'group-new' });
  });

  it('hides the group quick action when the group form is unavailable', async () => {
    const { capabilities } = setup(async () => [mainRow()]);
    renderChat(capabilities, { conversationId: DOC_MAIN }, new Set(['group-new'] as const));
    await screen.findByRole('button', { name: '给 mobe 选一个 harness' });
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
  });
});

describe('main Agent conversation on first use (journey A1)', () => {
  it('opens a fresh main Agent by address with the harness prompt and the local contact action', async () => {
    const { capabilities, send } = setup(async () => [mainRow()], { deliverable: true });
    const navigate = renderChat(capabilities, { targetUri: MAIN });
    expect(await screen.findByRole('button', { name: '给 mobe 选一个 harness' })).toBeVisible();
    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '给小林发消息：明天十点见' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(await screen.findByRole('dialog')).toBeVisible();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    fireEvent.click(screen.getByRole('button', { name: '给 mobe 选一个 harness' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: MAIN_ID, tab: 'run' });
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('给小林发消息：明天十点见');
  });

  it('keeps the harness prompt when the fresh main Agent cannot receive messages yet', async () => {
    const { capabilities, send } = setup(async () => [mainRow()], { deliverable: false });
    renderChat(capabilities, { targetUri: MAIN });
    expect(await screen.findByRole('button', { name: '给 mobe 选一个 harness' })).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });
});

describe('main Agent harness rule (contract README, Main Agent and Agent reset)', () => {
  it.each([
    ['an entry member with a kind', { members: [{ ref: MAIN, role: 'harness' }], params: { 'cell.entry': MAIN, 'cell.members': { [MAIN]: { kind: 'claude' } } } }],
    ['a harness member with a kind and no entry', { members: [{ ref: MAIN, role: 'harness' }], params: { 'cell.members': { [MAIN]: { kind: 'codex' } } } }],
  ])('shows no prompt when the cell has %s', async (_, cell) => {
    const { capabilities } = setup(async () => [mainRow()], null, async () => cell);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '新建群聊' })).toBeVisible();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
  });

  it('asks for a harness when the chosen entry member has no kind', async () => {
    const cell = { members: [{ ref: MAIN, role: 'harness' }, { ref: 'helper', role: 'harness' }],
      params: { 'cell.entry': MAIN, 'cell.members': { helper: { kind: 'codex' } } } };
    const { capabilities } = setup(async () => [mainRow()], null, async () => cell);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '给 mobe 选一个 harness' })).toBeVisible();
  });

  it('does not claim a missing harness when the cell cannot be read', async () => {
    const { capabilities } = setup(async () => [mainRow()], null, async () => { throw new Error('unavailable'); });
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '新建群聊' })).toBeVisible();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
  });
});

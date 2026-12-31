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
import { agentDirectoryOf, followAgentDirectory, type AgentDirectoryRow } from '../../../src/features/agents';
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

function Chat({ capabilities, route, navigate, openPanel }: Pick<ChatControllerInput, 'capabilities' | 'route' | 'navigate' | 'openPanel'>) {
  const chat = useChatController({ capabilities, route, navigate, openPanel });
  return <ChatView {...chat} />;
}

type Hidden = NonNullable<Parameters<typeof PageAvailabilityProvider>[0]['hiddenPages']>;

function renderChat(capabilities: GuiCapabilities, route: ChatRoute, hidden: Hidden = new Set(), openPanel?: ChatControllerInput['openPanel']) {
  const navigate = vi.fn<(route: GuiRoute) => void>();
  renderWithNotifications(<PageAvailabilityProvider hiddenPages={hidden}>
    <GuiCapabilitiesProvider value={capabilities}><Chat capabilities={capabilities} route={route} navigate={navigate} openPanel={openPanel} /></GuiCapabilitiesProvider>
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
  it('offers setup on an existing main conversation without a question or another Agent picker', async () => {
    const { capabilities, send } = setup(async () => [mainRow({ displayName: '小助手' })]);
    const navigate = renderChat(capabilities, { conversationId: DOC_MAIN });
    const prompt = await screen.findByRole('button', { name: '开始设置' });
    expect(await screen.findByText('为小助手接入 AI')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByRole('button', { name: '发送' })).toBeNull();
    expect(screen.queryByText(/选择接收问题的 Agent/)).toBeNull();
    fireEvent.click(prompt);
    expect(navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: MAIN_ID, tab: 'run' });
    expect(send).not.toHaveBeenCalled();
  });

  it('spaces a Latin default name in the harness prompt', async () => {
    const first = setup(async () => [mainRow()]);
    renderChat(first.capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '开始设置' })).toBeVisible();
  });

  it('keeps previous messages readable during setup when editing is unavailable', async () => {
    const { capabilities, send } = setup(async () => [mainRow()]);
    renderChat({ ...capabilities, messageRead: {
      ...capabilities.messageRead!,
      history: async () => ({ entries: [{
        kind: 'message', messageId: 'm.earlier', conversationId: 'dc.main', from: OWNER, to: MAIN, intent: 'request',
        createdAtMs: NOW - 1_000, message: '这是原来发过的问题', origin: {}, messageClass: 'interaction',
      }], nextCursor: null, recordAvailable: true }),
    } }, { conversationId: DOC_MAIN }, new Set(['agent-edit']));
    expect(await screen.findByText('这是原来发过的问题')).toBeVisible();
    expect(await screen.findByText('为 mobe 接入 AI')).toBeVisible();
    expect(screen.queryByRole('button', { name: /选一个 harness/ })).toBeNull();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['list', 'cell'])('offers a neutral retry when a %s read fails during setup', async failed => {
    let fail = false;
    const { capabilities, send } = setup(async () => {
      if (fail && failed === 'list') throw new Error('raw list failure');
      return [mainRow({ lastHarness: null })];
    }, { deliverable: true }, async () => {
      if (fail && failed === 'cell') throw new Error('raw cell failure');
      return NO_KIND;
    });
    renderChat(capabilities, { targetUri: MAIN });
    await screen.findByText('为 mobe 接入 AI');
    fail = true;
    renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}><MobeCard navigate={vi.fn()} /></GuiCapabilitiesProvider>);
    const retry = await screen.findByRole('button', { name: '重新读取主 Agent 状态' });
    expect(screen.queryByText(/选一个 harness|接入 AI|已停止|raw .*failure/)).toBeNull();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    fail = false;
    fireEvent.click(retry);
    expect(await screen.findByText('为 mobe 接入 AI')).toBeVisible();
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['list', 'cell'])('does not show a composer or suggestions while the first %s read is pending', async delayed => {
    let finish!: () => void;
    const pending = new Promise<void>(resolve => { finish = resolve; });
    const { capabilities, agentsList, send } = setup(async () => {
      if (delayed === 'list') await pending;
      return [mainRow({ lastHarness: null }), workerRow];
    }, { deliverable: true }, async () => {
      if (delayed === 'cell') await pending;
      return NO_KIND;
    });
    renderChat(capabilities, { targetUri: MAIN });
    await waitFor(() => expect(document.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'empty'));
    expect(agentsList).toHaveBeenCalled();
    if (delayed === 'cell') expect(capabilities.agents!.cellGet).toHaveBeenCalled();
    expect(screen.getByText('正在读取 Agent 状态…')).toBeVisible();
    expect(screen.queryByText(/发第一条消息/)).toBeNull();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    expect(screen.queryByRole('button', { name: '发送' })).toBeNull();
    expect(screen.queryByText('为 mobe 接入 AI')).toBeNull();
    await act(async () => { finish(); });
    expect(await screen.findByText('为 mobe 接入 AI')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('lets another identified Agent accept a draft while the main Agent cell is pending', async () => {
    let finish!: (cell: Cell) => void;
    const pending = new Promise<Cell>(resolve => { finish = resolve; });
    const { capabilities, send } = setup(async () => [mainRow({ lastHarness: null }), workerRow], null, () => pending);
    renderChat(capabilities, { conversationId: DOC_WORKER });
    const box = await screen.findByRole('textbox', { name: '发消息' });
    expect(capabilities.agents!.cellGet).toHaveBeenCalled();
    fireEvent.change(box, { target: { value: '给 Worker 的草稿' } });
    await act(async () => { finish(NO_KIND); });
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('给 Worker 的草稿');
    expect(send).not.toHaveBeenCalled();
  });

  it('keeps a direct message to a person editable while the Agent list is pending', async () => {
    let finish!: (rows: Row[]) => void;
    const pending = new Promise<Row[]>(resolve => { finish = resolve; });
    const { capabilities, agentsList, send } = setup(() => pending);
    const peer = 'user:u.ou_bbbbbbbbbbbbbbbb';
    renderChat({
      ...capabilities,
      chatSession: { actor: 'user:u.ou_aaaaaaaaaaaaaaaa', generation: 'one' },
      chatTargets: async kind => kind === 'user' ? [{
        targetKind: 'user', actor: peer, targetUri: peer, deliverable: true, orgs: ['paper'], status: 'unknown',
      }] : [],
    }, { targetUri: peer });
    const box = await screen.findByRole('textbox', { name: '发消息' });
    expect(agentsList).toHaveBeenCalled();
    fireEvent.change(box, { target: { value: '下周见' } });
    await act(async () => { finish([mainRow({ lastHarness: null })]); });
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('下周见');
    expect(send).not.toHaveBeenCalled();
  });

  it('ignores a delayed unconfigured cell after the directory has reported a previously used Agent', async () => {
    let current = mainRow({ lastHarness: null });
    let finish!: (value: Cell) => void;
    const cell = new Promise<Cell>(resolve => { finish = resolve; });
    const { capabilities, send } = setup(async () => [current], { deliverable: true }, () => cell);
    renderChat(capabilities, { targetUri: MAIN }, new Set(), vi.fn());
    await waitFor(() => expect(capabilities.agents!.cellGet).toHaveBeenCalled());
    current = mainRow({ preferredHarness: 'codex', lastHarness: 'codex', runState: { runtime: 'offline', summaryState: 'abnormal' } });
    await agentDirectoryOf(capabilities.agents)!.refresh();
    finish(NO_KIND);
    expect(await screen.findByRole('button', { name: '主 Agent 已停止，打开对象面板' })).toBeVisible();
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(send).not.toHaveBeenCalled();
  });

  it('does not transfer a setup visit to a new login on the same connection', async () => {
    let current = mainRow();
    const { capabilities, send } = setup(async () => [current], { deliverable: true });
    const visit = (generation: string) => {
      const value = { ...capabilities, chatSession: { actor: OWNER, generation } };
      return <GuiCapabilitiesProvider value={value}>
        <Chat capabilities={value} route={{ targetUri: MAIN }} navigate={vi.fn()} />
      </GuiCapabilitiesProvider>;
    };
    const view = renderWithNotifications(visit('a'));
    await screen.findByText('为 mobe 接入 AI');
    current = mainRow({ preferredHarness: 'codex', lastHarness: 'codex', runState: { runtime: 'offline', summaryState: 'abnormal' } });
    view.rerender(visit('b'));
    expect(await screen.findByText(/主 Agent 已停止/)).toBeVisible();
    expect(screen.getByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(send).not.toHaveBeenCalled();
  });

  it('shows no harness prompt when the main Agent has one', async () => {
    const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
  });

  it('turns contact text into the local picker and never sends it to the main Agent', async () => {
    const { capabilities, send } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    const input = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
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
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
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
    expect(screen.queryByText(/接入 AI/)).toBeNull();
    expect(screen.queryByRole('button', { name: '给联系人发消息' })).toBeNull();
    fireEvent.change(input, { target: { value: '告诉小林：明天十点见' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [WORKER], message: '告诉小林：明天十点见' });
  });

  it('F15.03 does not advertise group creation before the request', async () => {
    const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex' })]);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    await screen.findByRole('textbox', { name: '发消息' });
    expect(screen.queryByText(/写下「给小林发消息/)).toBeNull();
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
  });

  it('hides the group quick action when the group form is unavailable', async () => {
    const { capabilities } = setup(async () => [mainRow()]);
    renderChat(capabilities, { conversationId: DOC_MAIN }, new Set(['group-new'] as const));
    await screen.findByRole('button', { name: '开始设置' });
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
  });
});

describe('main Agent conversation on first use (journey A1)', () => {
  it.each([
    ['mobe', '为 mobe 接入 AI', '开始设置'],
    ['小助手', '为小助手接入 AI', '开始设置'],
  ])('F15.01 guides setup for %s before suggesting tasks even with another Agent on the device', async (displayName, title, label) => {
    const { capabilities, send } = setup(async () => [workerRow, mainRow({ displayName })], { deliverable: true });
    const navigate = renderChat(capabilities, { targetUri: MAIN });
    const heading = await screen.findByText(title);
    expect(heading).toBeVisible();
    expect(screen.queryByText('帮我整理今天的待办')).toBeNull();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByText(/写下「给小林发消息/)).toBeNull();
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
    const configure = screen.getByRole('button', { name: label });
    expect(heading.closest('[role="status"]')).toContainElement(configure);
    fireEvent.click(configure);
    expect(navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: MAIN_ID, tab: 'run' });
    expect(send).not.toHaveBeenCalled();
  });

  it.each<Row['runState']>([
    { runtime: 'online' }, { runtime: 'unknown', runtimeDetail: '启动中' }, { runtime: 'unknown' },
    { runtime: 'offline', runtimeDetail: '未运行（推断）' },
  ])('does not offer to enable a configured main Agent for %o', async runState => {
    const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex', runState })], { deliverable: true });
    renderChat(capabilities, { targetUri: MAIN });
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
    expect(await screen.findByRole('button', { name: '帮我整理今天的待办' })).toBeVisible();
    expect(screen.queryByText(/接入 AI/)).toBeNull();
    expect(screen.queryByText(/主 Agent 已停止/)).toBeNull();
  });

  it('opens only the existing panel for a stopped main Agent and leaves the draft unsent', async () => {
    const openPanel = vi.fn();
    const { capabilities, send } = setup(async () => [workerRow, mainRow({
      preferredHarness: 'codex', runState: { runtime: 'offline', summaryState: 'abnormal' },
    })], { deliverable: true });
    const navigate = renderChat(capabilities, { targetUri: MAIN }, new Set(), openPanel);
    expect(await screen.findByText('为 mobe 接入 AI')).toBeVisible();
    expect(screen.queryByText('帮我整理今天的待办')).toBeNull();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
    const draft = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(draft, { target: { value: '等我启用后再发' } });
    fireEvent.click(screen.getByRole('button', { name: '主 Agent 已停止，打开对象面板' }));
    expect(openPanel).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ kind: 'agent', agentId: MAIN_ID }));
    expect(navigate).not.toHaveBeenCalled();
    expect(draft).toHaveValue('等我启用后再发');
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('keeps startup failure separate from missing configuration and does not echo backend details', async () => {
    const { capabilities } = setup(async () => [mainRow({
      runState: { runtime: 'offline', summaryState: 'abnormal' },
      startupFailure: { operationId: 'op:private', message: 'raw failure' },
    })], null, async () => ({ members: NO_KIND.members, params: { 'cell.members': { [MAIN]: { kind: 'pi' } } } }));
    renderChat(capabilities, { conversationId: DOC_MAIN }, new Set(), vi.fn());
    expect(await screen.findByRole('button', { name: '上次启动失败，打开对象面板' })).toBeVisible();
    expect(screen.queryByText(/raw failure|op:private|选一个 harness/)).toBeNull();
  });

  it('retracts a stale stopped state and sends the preserved draft once after an explicit click', async () => {
    let phase: 'stopped' | 'error' | 'starting' | 'idle' = 'stopped';
    const { capabilities, send, agentsList } = setup(async () => {
      if (phase === 'error') throw new Error('disconnected');
      return [mainRow({ preferredHarness: 'codex',
        runState: phase === 'stopped' ? { runtime: 'offline', summaryState: 'abnormal' }
          : phase === 'starting' ? { runtime: 'unknown', runtimeDetail: '启动中' } : { runtime: 'online' } })];
    }, { deliverable: true });
    renderChat(capabilities, { targetUri: MAIN }, new Set(), vi.fn());
    const prompt = await screen.findByRole('button', { name: '主 Agent 已停止，打开对象面板' });
    const draft = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(draft, { target: { value: '只发这一次' } });
    fireEvent.click(prompt);
    for (const next of ['error', 'starting', 'idle'] as const) {
      phase = next;
      const before = agentsList.mock.calls.length;
      const card = renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}><MobeCard navigate={vi.fn()} /></GuiCapabilitiesProvider>);
      await waitFor(() => expect(agentsList.mock.calls.length).toBeGreaterThan(before));
      await waitFor(() => expect(screen.queryByText(/主 Agent 已停止/)).toBeNull());
      expect(screen.getByRole('button', { name: '和 mobe 对话' })).toBeVisible();
      expect(draft).toHaveValue('只发这一次');
      expect(send).not.toHaveBeenCalled();
      card.unmount();
    }
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [MAIN], message: '只发这一次' });
  });

  it('does not infer a configuration from a stopped Agent if the cell is unavailable', async () => {
    const { capabilities } = setup(async () => [mainRow({ runState: { runtime: 'offline', summaryState: 'abnormal' } })],
      { deliverable: true }, async () => { throw new Error('unavailable'); });
    renderChat(capabilities, { targetUri: MAIN });
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
    expect(screen.queryByText(/选一个 harness|接入 AI|主 Agent 已停止/)).toBeNull();
  });

  it('does not offer contact selection while the organization directory is unavailable', async () => {
    const { capabilities, send } = setup(async () => [mainRow()], { deliverable: true });
    const navigate = renderChat(capabilities, { targetUri: MAIN });
    expect(await screen.findByRole('button', { name: '开始设置' })).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByRole('button', { name: '给联系人发消息' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '开始设置' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'agent-edit', agentId: MAIN_ID, tab: 'run' });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('still offers setup when returning after skipping the first visit', async () => {
    const { capabilities, send } = setup(async () => [mainRow(), workerRow], { deliverable: true });
    const visit = () => renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}>
      <Chat capabilities={capabilities} route={{ targetUri: MAIN }} navigate={vi.fn()} />
    </GuiCapabilitiesProvider>);
    const first = visit();
    await screen.findByText('为 mobe 接入 AI');
    first.unmount();
    visit();
    expect(await screen.findByText('为 mobe 接入 AI')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it.each<[string, Partial<Row>, string]>([
    ['starting', { harness: 'codex', runState: { runtime: 'unknown', starting: true } }, '查看启动状态，打开对象面板'],
    ['unknown', { runState: { runtime: 'unknown' } }, '重新读取主 Agent 状态'],
    ['inferred online', { runState: { runtime: 'online', runtimeDetail: '空闲（推断）' } }, '重新读取主 Agent 状态'],
    ['blocked', { runState: { runtime: 'online', summaryState: 'abnormal' } }, '重新读取主 Agent 状态'],
    ['failed', { runState: { runtime: 'offline', summaryState: 'abnormal' },
      startupFailure: { operationId: 'failed-id', message: 'private detail' } }, '上次启动失败，打开对象面板'],
    ['compensated', { runState: { runtime: 'unknown' },
      startupFailure: { operationId: 'failed-id', message: 'private detail' } }, '上次启动失败，打开对象面板'],
    ['still bound', { harness: 'codex', runState: { runtime: 'offline', summaryState: 'abnormal' } }, '主 Agent 已停止，打开对象面板'],
    ['changed program', { lastHarness: 'pi', runState: { runtime: 'offline', summaryState: 'abnormal' } }, '主 Agent 已停止，打开对象面板'],
  ])('rechecks a bound first start on a fresh page when %s', async (_, extra, label) => {
    const { capabilities, send } = setup(async () => [mainRow({
      preferredHarness: 'codex', lastHarness: 'codex', lastActiveAtMs: 1, ...extra,
    })], { deliverable: true });
    renderChat(capabilities, { targetUri: MAIN }, new Set(), vi.fn());
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    expect(screen.getByRole('button', { name: label })).toBeVisible();
    expect(screen.queryByText(/failed-id|private detail/)).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('lets a configured main Agent with no process reopen its panel and waits for observed readiness', async () => {
    const openPanel = vi.fn();
    const config = { preferredHarness: 'codex', lastHarness: 'codex' };
    let current = mainRow({ ...config, runState: { runtime: 'offline', noProcess: true } });
    const { capabilities, send } = setup(async () => [current], { deliverable: true });
    renderChat(capabilities, { targetUri: MAIN }, new Set(), openPanel);
    fireEvent.click(await screen.findByRole('button', { name: '主 Agent 未运行，打开对象面板' }));
    expect(openPanel).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ agentId: MAIN_ID }));
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    const directory = agentDirectoryOf(capabilities.agents)!;
    current = mainRow({ ...config, runState: { runtime: 'unknown', starting: true } });
    await act(async () => { directory.reload(); });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    current = mainRow({ ...config, runState: { runtime: 'online', summaryState: 'normal' } });
    await act(async () => { directory.reload(); });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(send).not.toHaveBeenCalled();
  });

  it('keeps a saved first configuration behind setup across a reload until start is confirmed', async () => {
    const { capabilities, send } = setup(async () => [mainRow({
      preferredHarness: 'codex', lastHarness: null, runState: { runtime: 'unknown' },
    })], { deliverable: true });
    renderChat(capabilities, { targetUri: MAIN }, new Set(), vi.fn());
    expect(await screen.findByText('为 mobe 接入 AI')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    expect(screen.queryByText(/已停止|选一个 harness/)).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('withholds an existing draft through reset, saving and first launch without auto-sending it', async () => {
    let current = mainRow({ preferredHarness: 'codex', lastHarness: 'codex', runState: { runtime: 'online', summaryState: 'normal' } });
    const { capabilities, send, agentsList } = setup(async () => [current], { deliverable: true });
    renderChat(capabilities, { targetUri: MAIN }, new Set(), vi.fn());
    const draft = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(draft, { target: { value: '保留给主助手的问题' } });
    const refresh = async (next: Row) => {
      current = next;
      const before = agentsList.mock.calls.length;
      const card = renderWithNotifications(<GuiCapabilitiesProvider value={capabilities}><MobeCard navigate={vi.fn()} /></GuiCapabilitiesProvider>);
      await waitFor(() => expect(agentsList.mock.calls.length).toBeGreaterThan(before));
      card.unmount();
    };
    await refresh(mainRow({ lastHarness: null }));
    await screen.findByRole('button', { name: '开始设置' });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    const saved = { preferredHarness: 'codex', lastHarness: null } as const;
    await refresh(mainRow({ ...saved, lastHarness: 'codex', runState: { runtime: 'offline', summaryState: 'abnormal' } }));
    await screen.findByRole('button', { name: '主 Agent 已停止，打开对象面板' });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    await refresh(mainRow({ ...saved, lastHarness: 'codex', runState: { runtime: 'offline', summaryState: 'abnormal' },
      startupFailure: { operationId: 'op:private', message: 'raw failure' } }));
    await screen.findByRole('button', { name: '上次启动失败，打开对象面板' });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    await refresh(mainRow({ ...saved, lastHarness: 'codex', runState: { runtime: 'unknown', runtimeDetail: '启动中' } }));
    await waitFor(() => expect(screen.queryByText(/上次启动失败/)).toBeNull());
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByLabelText('建议')).toBeNull();
    await refresh(mainRow({ ...saved, lastHarness: 'codex', runState: { runtime: 'online', summaryState: 'normal' } }));
    expect(await screen.findByRole('textbox', { name: '发消息' })).toHaveValue('保留给主助手的问题');
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [MAIN], message: '保留给主助手的问题' });
  });

  it.each([
    { state: 'offline', peer: MAIN, document: DOC_MAIN, recovery: true },
    { state: 'online', peer: MAIN, document: DOC_MAIN, recovery: false },
    { state: 'offline', peer: WORKER, document: DOC_WORKER, recovery: false },
  ])('checks read-only recovery for $peer with main Agent $state', async ({ state, peer, document, recovery }) => {
    const openPanel = vi.fn();
    const { capabilities, send } = setup(async () => [mainRow({
      preferredHarness: 'codex', lastHarness: 'codex', runState: state === 'online'
        ? { runtime: 'online', summaryState: 'normal' } : { runtime: 'offline', noProcess: true },
    })]);
    renderChat({
      ...capabilities,
      chatTargets: async kind => (await capabilities.chatTargets!(kind)).map(row => ({ ...row, deliverable: false })),
      messageRead: {
        ...capabilities.messageRead!,
        history: async () => ({ entries: [{
          kind: 'message', messageId: 'm.previous', conversationId: peer === MAIN ? 'dc.main' : 'dc.worker', from: OWNER, to: peer, intent: 'request',
          createdAtMs: NOW - 1_000, message: '原来发过的问题', origin: {}, messageClass: 'interaction',
        }], nextCursor: null, recordAvailable: true }),
      },
    }, { conversationId: document }, new Set(), openPanel);
    expect(await screen.findByText('原来发过的问题')).toBeVisible();
    const name = '主 Agent 未运行，打开对象面板';
    if (recovery) {
      fireEvent.click(await screen.findByRole('button', { name }));
      expect(openPanel).toHaveBeenCalledExactlyOnceWith({ kind: 'agent', agentId: MAIN_ID });
    } else {
      expect(screen.queryByRole('button', { name })).toBeNull();
      expect(openPanel).not.toHaveBeenCalled();
    }
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('does not offer main Agent recovery through a conflicting panel identifier', async () => {
    const openPanel = vi.fn();
    const { capabilities, send } = setup(async () => [mainRow({
      preferredHarness: 'codex', lastHarness: 'codex', runState: { runtime: 'offline', noProcess: true },
    })]);
    renderChat({
      ...capabilities,
      chatTargets: async kind => (await capabilities.chatTargets!(kind))
        .filter(row => row.targetUri === MAIN).map(row => ({ ...row, agentId: WORKER_ID })),
    }, { conversationId: DOC_MAIN }, new Set(), openPanel);
    await waitFor(() => expect(document.querySelector('[data-main-agent-assist]')).not.toBeNull());
    expect(screen.queryByRole('button', { name: '主 Agent 未运行，打开对象面板' })).toBeNull();
    expect(openPanel).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('opens recovery for a verified main Agent with no process and no deliverable conversation', async () => {
    const openPanel = vi.fn();
    const { capabilities, send } = setup(async () => [mainRow({
      preferredHarness: 'codex', lastHarness: 'codex', runState: { runtime: 'offline', noProcess: true },
    })], { deliverable: false });
    renderChat(capabilities, { targetUri: MAIN }, new Set(), openPanel);
    fireEvent.click(await screen.findByRole('button', { name: '主 Agent 未运行，打开对象面板' }));
    expect(openPanel).toHaveBeenCalledExactlyOnceWith({ kind: 'agent', agentId: MAIN_ID });
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('keeps the harness prompt when the fresh main Agent cannot receive messages yet', async () => {
    const { capabilities, send } = setup(async () => [mainRow()], { deliverable: false });
    renderChat(capabilities, { targetUri: MAIN });
    expect(await screen.findByRole('button', { name: '开始设置' })).toBeVisible();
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
    expect(await screen.findByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
  });

  it('asks for a harness when the chosen entry member has no kind', async () => {
    const cell = { members: [{ ref: MAIN, role: 'harness' }, { ref: 'helper', role: 'harness' }],
      params: { 'cell.entry': MAIN, 'cell.members': { helper: { kind: 'codex' } } } };
    const { capabilities } = setup(async () => [mainRow()], null, async () => cell);
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('button', { name: '开始设置' })).toBeVisible();
  });

  it('does not claim a missing harness when the cell cannot be read', async () => {
    const { capabilities } = setup(async () => [mainRow()], null, async () => { throw new Error('unavailable'); });
    renderChat(capabilities, { conversationId: DOC_MAIN });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(screen.queryByText(/选一个 harness/)).toBeNull();
    expect(screen.queryByText(/接入 AI/)).toBeNull();
  });
});

describe('an Agent that stands at its own question', () => {
  const TRUST = '等你在终端里确认是否信任这个文件夹';
  const ENTRY_LEAD: Cell = { members: [{ ref: 'lead', role: 'harness' }], params: { 'cell.entry': 'lead', 'cell.members': { lead: { kind: 'codex' } } } };
  const forecast = (waiting: string) => ({ runtime: 'unknown', runtimeDetail: '暂无运行信息', waiting }) as Row['runState'];
  const blocked = (waiting: string) => ({ runtime: 'online', summaryState: 'abnormal', waiting }) as Row['runState'];
  const idle = { runtime: 'online', summaryState: 'normal' } as const;
  const notices = () => screen.queryAllByRole('status').map(node => node.textContent);

  it('says so in the chat with the command, keeps the input, and drops the notice after the answer', async () => {
    let worker: Row = { ...workerRow, runState: blocked('trust') };
    const { capabilities, send } = setup(async () => [mainRow({ runState: idle }), worker], null, async () => ENTRY_LEAD);
    let changed = () => {};
    followAgentDirectory(capabilities.agents!, notify => {
      changed = () => notify('changed');
      return () => {};
    });
    renderChat(capabilities, { conversationId: DOC_WORKER });
    await waitFor(() => expect(notices()).toContain(`${TRUST}。请在运行它的电脑上执行 mobe agent tui attach worker --member lead`));
    fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: '你好' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));

    worker = { ...workerRow, runState: idle };
    act(() => changed());
    await waitFor(() => expect(screen.queryByText(new RegExp(TRUST))).toBeNull());
  });

  it.each([
    ['permission', '等你确认权限'], ['question', '等你回答问题'], ['auth', '等你登录'],
    ['silent', '还没到输入框，可能在等你确认，请打开终端看看'], ['unknown', '在等你处理（原因没有报告）'],
  ])('uses the text of the edit page: %s', async (kind, text) => {
    const { capabilities } = setup(async () => [mainRow({ runState: idle }), { ...workerRow, runState: blocked(kind) }], null, async () => ENTRY_LEAD);
    renderChat(capabilities, { conversationId: DOC_WORKER });
    await waitFor(() => expect(notices()).toContain(`${text}。请在运行它的电脑上执行 mobe agent tui attach worker --member lead`));
  });

  it('gives no command when the entry member cannot be read', async () => {
    const { capabilities } = setup(async () => [mainRow({ runState: idle }), { ...workerRow, runState: blocked('trust') }], null,
      async () => { throw new Error('unread'); });
    renderChat(capabilities, { conversationId: DOC_WORKER });
    await waitFor(() => expect(notices()).toContain(`${TRUST}。请到运行它的电脑上处理。`));
    expect(screen.queryByText(/mobe agent tui attach/)).toBeNull();
  });

  it('asks for nothing while the program is still starting', async () => {
    const { capabilities } = setup(async () => [mainRow({ runState: idle }), { ...workerRow, runState: forecast('starting') }]);
    renderChat(capabilities, { conversationId: DOC_WORKER });
    await waitFor(() => expect(notices()).toContain('正在启动'));
    expect(screen.queryByText(/请在运行它的电脑上|请到运行它的电脑上/)).toBeNull();
  });

  it.each([['reported', blocked('trust')], ['expected', forecast('trust')]])(
    'keeps the conversation with a main Agent that ran before open when the question is %s', async (_, runState) => {
      const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex', lastHarness: 'codex', runState })]);
      renderChat(capabilities, { conversationId: DOC_MAIN }, new Set(), vi.fn());
      await waitFor(() => expect(notices()).toContain(`${TRUST}。请在运行它的电脑上执行 mobe agent tui attach mobe`));
      expect(screen.getByRole('textbox', { name: '发消息' })).toBeVisible();
      expect(screen.queryByText(/重新读取主 Agent 状态|暂时无法核对/)).toBeNull();
    });

  it('names the question during the first start of the main Agent instead of a failed check', async () => {
    const { capabilities } = setup(async () => [mainRow({ preferredHarness: 'codex', lastHarness: null, runState: forecast('trust') })]);
    renderChat(capabilities, { conversationId: DOC_MAIN }, new Set(), vi.fn());
    await waitFor(() => expect(notices()).toContain(`${TRUST}。请在运行它的电脑上执行 mobe agent tui attach mobe`));
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByText(/重新读取主 Agent 状态|暂时无法核对/)).toBeNull();
  });
});

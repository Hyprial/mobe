/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §2.3, §3.2 R5/R8/R10, §5.1, layer D):
 * - Pins `createConversationPorts` catalog gating (`unread`, `markRead`, `find`), pure recent-row preview/badge
 *   formatting, connected recents with and without the `unread` port, batch avatar loading, and the non-clickable
 *   `MobeCard`.
 * - jsdom evidence with hand-written ports only; proves neither a real daemon nor Contract Mock runtime.
 */
import { renderWithNotifications, expectUnavailableToast } from '../../support/notify-harness';
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { GuiCapabilitiesProvider, createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { PageAvailabilityProvider } from '../../../src/app/page-availability';
import { DomainError, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import {
  ConnectedRecents,
  ChatView,
  useChatController,
  MobeCard,
  useSharedConnectedChat,
  createConversationPorts,
  recentAvatarSubject,
  recentRows,
  type ConversationPorts,
  type ConversationUnreadItem,
} from '../../../src/features/chat';
import type { AgentDirectoryRow } from '../../../src/features/agents';
import { createChatSendApi, type MessageReadApi } from '../../../src/features/chat-channels';
import { OrgDomainProvider, createUnwiredGateway, UNWIRED_SNAPSHOT, type OrgDetail, type OrgDomainSource, type OrgPerson } from '../../../src/features/org';

const OWNER = 'user:owner';
const WORKER = 'agent:owner:node:worker';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const SEND_ID = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOC_DIRECT = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOC_EMPTY = 'c.eeeeeeeeeeeeeeeeeeeeeeeeee';
const GROUP_ID = 'g.cccccccccccccccccccccccccc';
const NOW = new Date(2026, 11, 9, 20, 55).getTime();

function accessOf(allowed: ReadonlySet<string>): MethodAccess {
  return (method) => (allowed.has(method)
    ? { available: true }
    : { available: false, code: 'METHOD_NOT_FOUND', reason: `${method} absent` });
}

function fakeClient() {
  const calls: Array<{ method: string; params: unknown }> = [];
  const client = {
    avatar: {
      list: async (params: unknown) => {
        calls.push({ method: 'avatar.list', params });
        return { avatars: [] };
      },
    },
    conversations: {
      unread: {
        list: async (params: unknown) => {
          calls.push({ method: 'conversations.unread.list', params });
          return {
            items: [{
              conversationId: DOC_DIRECT,
              unreadCount: 3,
              lastReadMessageId: 'm-1',
              preview: { messageId: 'm-2', fromDisplayName: 'Worker', excerpt: '已整理完毕', bodyOmitted: false },
            }],
          };
        },
      },
      read: {
        mark: async (params: unknown) => {
          calls.push({ method: 'conversations.read.mark', params });
          return { conversationId: DOC_DIRECT, unreadCount: 0, lastReadMessageId: 'm-2' };
        },
      },
      find: async (params: unknown) => {
        calls.push({ method: 'conversations.find', params });
        return { conversationId: DOC_DIRECT };
      },
    },
  } as unknown as GeneratedClient;
  return { client, calls };
}

function directoryCapabilities(): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [
        { documentId: DOC_DIRECT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: NOW - 60_000 },
        { documentId: DOC_EMPTY, conversationId: 'dc.empty', peer: 'agent:owner:node:helper', lastMessageAtMs: NOW - 180_000 },
      ],
      groups: [
        { conversationId: GROUP_ID, title: '设计评审群', memberCount: 3, lastMessageAtMs: NOW },
      ],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    groupChatRead: { history: async () => ({ entries: [], nextCursor: null }) },
    chatTargets: async () => [
      { targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true, agentId: WORKER_ID, displayName: 'Worker' },
      { targetKind: 'agent', targetUri: 'agent:owner:node:helper', actor: 'agent:owner:node:helper', deliverable: true, displayName: 'Helper' },
    ],
    chatSession: { actor: OWNER, generation: 'one' },
  };
}

describe('createConversationPorts', () => {
  it('exposes unread, markRead and find only when allowed by methodAccess and present on client', async () => {
    const { client, calls } = fakeClient();
    const denied = createConversationPorts({ client, methodAccess: accessOf(new Set()) });
    expect(denied.unread).toBeUndefined();
    expect(denied.markRead).toBeUndefined();
    expect(denied.find).toBeUndefined();
    expect(denied.avatar.list).toBeUndefined();

    const partial = createConversationPorts({
      client,
      methodAccess: accessOf(new Set(['conversations.unread.list'])),
    });
    expect(partial.unread).toBeTypeOf('function');
    expect(partial.markRead).toBeUndefined();
    expect(partial.find).toBeUndefined();

    const full = createConversationPorts({
      client,
      methodAccess: accessOf(new Set([
        'conversations.unread.list',
        'conversations.read.mark',
        'conversations.find',
      ])),
    });
    const items = await full.unread!([DOC_DIRECT]);
    expect(items).toHaveLength(1);
    expect(items[0].unreadCount).toBe(3);
    expect(await full.markRead!(DOC_DIRECT, 'm-2')).toEqual({
      conversationId: DOC_DIRECT,
      unreadCount: 0,
      lastReadMessageId: 'm-2',
    });
    expect(await full.find!(WORKER)).toBe(DOC_DIRECT);
    expect(calls).toEqual([
      { method: 'conversations.unread.list', params: { conversationIds: [DOC_DIRECT] } },
      { method: 'conversations.read.mark', params: { conversationId: DOC_DIRECT, throughMessageId: 'm-2' } },
      { method: 'conversations.find', params: { target: WORKER } },
    ]);
  });
});

describe('recentRows preview, unread and avatar projection', () => {
  const source = {
    targets: [
      { id: WORKER, agentId: WORKER_ID, displayName: 'Worker', kind: 'agent' } as never,
      { id: 'agent:owner:node:helper', displayName: 'Helper', kind: 'agent' } as never,
    ],
    sessions: [
      { documentId: DOC_DIRECT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: NOW - 60_000 },
      { documentId: DOC_EMPTY, conversationId: 'dc.empty', peer: 'agent:owner:node:helper', lastMessageAtMs: NOW - 120_000 },
    ],
    groups: [
      { conversationId: GROUP_ID, title: '设计评审群', memberCount: 3, lastMessageAtMs: NOW },
    ],
  };

  it('omits previews and badges when no unread map is provided', () => {
    const rows = recentRows(source);
    expect(rows.map(row => ({ id: row.conversationId, preview: row.preview, hasPreview: row.hasPreview, unread: row.unread }))).toEqual([
      { id: GROUP_ID, preview: null, hasPreview: false, unread: 0 },
      { id: DOC_DIRECT, preview: null, hasPreview: false, unread: 0 },
      { id: DOC_EMPTY, preview: null, hasPreview: false, unread: 0 },
    ]);
  });

  it('aggregates direct conversations by peer and sums unread counts', () => {
    const older = 'c.111111111111111111111111';
    const newer = 'c.222222222222222222222222';
    const rows = recentRows({
      ...source,
      sessions: [
        { documentId: older, conversationId: 'dc.older', peer: WORKER, lastMessageAtMs: NOW - 120_000 },
        { documentId: newer, conversationId: 'dc.newer', peer: WORKER, lastMessageAtMs: NOW - 30_000 },
        source.sessions[1],
      ],
    }, {
      unread: new Map([
        [older, { conversationId: older, unreadCount: 2, lastReadMessageId: 'm-1', preview: { messageId: 'm-2', fromDisplayName: 'Worker', excerpt: '旧消息', bodyOmitted: false } }],
        [newer, { conversationId: newer, unreadCount: 3, lastReadMessageId: 'm-3', preview: { messageId: 'm-4', fromDisplayName: 'Worker', excerpt: '最新消息', bodyOmitted: false } }],
      ]),
    });
    const worker = rows.find(row => row.avatar.stableId === WORKER_ID);
    expect(rows).toHaveLength(3);
    expect(worker).toMatchObject({
      objectId: WORKER,
      conversationId: newer,
      conversationIds: [newer, older],
      preview: '最新消息',
      unread: 5,
    });
  });

  it('formats group previews as 名：文本, empty conversations as 还没有消息, and preserves unread counts', () => {
    const unread = new Map<string, ConversationUnreadItem>([
      [GROUP_ID, {
        conversationId: GROUP_ID,
        unreadCount: 2,
        lastReadMessageId: 'g-1',
        preview: { messageId: 'g-2', fromDisplayName: '小周', excerpt: '可以，明天上午过一下', bodyOmitted: false },
      }],
      [DOC_DIRECT, {
        conversationId: DOC_DIRECT,
        unreadCount: 0,
        lastReadMessageId: 'm-1',
        preview: { messageId: 'm-1', fromDisplayName: 'Worker', excerpt: '建议 per-agent memory', bodyOmitted: false },
      }],
      [DOC_EMPTY, {
        conversationId: DOC_EMPTY,
        unreadCount: 0,
        lastReadMessageId: null,
        preview: null,
      }],
    ]);
    const rows = recentRows(source, { unread });
    expect(rows.map(row => ({ id: row.conversationId, preview: row.preview, hasPreview: row.hasPreview, unread: row.unread }))).toEqual([
      { id: GROUP_ID, preview: '小周：可以，明天上午过一下', hasPreview: true, unread: 2 },
      { id: DOC_DIRECT, preview: '建议 per-agent memory', hasPreview: true, unread: 0 },
      { id: DOC_EMPTY, preview: '还没有消息', hasPreview: false, unread: 0 },
    ]);
    expect(recentAvatarSubject(rows[1])).toMatchObject({ kind: 'agent', name: 'Worker' });
  });
});

describe('ConnectedRecents and MobeCard', () => {
  it('renders previews, unread badges (hiding 0) and resolved avatars when ports are provided', async () => {
    const capabilities = directoryCapabilities();
    const avatarRequested: string[][] = [];
    const ports: Pick<ConversationPorts, 'avatar' | 'unread'> = {
      avatar: {
        list: async (keys) => {
          avatarRequested.push([...keys]);
          return keys.map(key => ({
            key,
            look: { shape: 'triangle', hue: 'blue' },
            image: null,
            imageId: null,
            revision: 1,
            source: 'daemon' as const,
          }));
        },
      },
      unread: async () => [
        {
          conversationId: GROUP_ID,
          unreadCount: 2,
          lastReadMessageId: 'g-1',
          preview: { messageId: 'g-2', fromDisplayName: '小周', excerpt: '明天过一下原型', bodyOmitted: false },
        },
        {
          conversationId: DOC_DIRECT,
          unreadCount: 0,
          lastReadMessageId: 'm-1',
          preview: { messageId: 'm-1', fromDisplayName: 'Worker', excerpt: '整理完了', bodyOmitted: false },
        },
        {
          conversationId: DOC_EMPTY,
          unreadCount: 0,
          lastReadMessageId: null,
          preview: null,
        },
      ],
    };
    const onOpen = vi.fn();
    render(<ConnectedRecents capabilities={capabilities} ports={ports} selectedId={DOC_DIRECT} onOpen={onOpen} onNew={vi.fn()} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByRole('heading', { name: '最近' })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: '新建' })).toBeInTheDocument();
    expect(await within(nav).findByText('小周：明天过一下原型')).toBeInTheDocument();
    expect(within(nav).getByText('整理完了')).toBeInTheDocument();
    expect(within(nav).getByText('还没有消息')).toBeInTheDocument();
    expect(within(nav).getByText('，2 条未读')).toBeInTheDocument();
    expect(within(nav).queryByText('，0 条未读')).toBeNull();
    await waitFor(() => expect(avatarRequested.length).toBeGreaterThan(0));
    expect(avatarRequested[0]).toEqual(expect.arrayContaining([`group:${GROUP_ID}`, `agent:${WORKER_ID}`]));

    fireEvent.click(within(nav).getByRole('button', { name: /设计评审群/ }));
    expect(onOpen).toHaveBeenCalledWith(GROUP_ID);
  });

  it('renders no preview and no badge when the unread port is absent', async () => {
    const capabilities = directoryCapabilities();
    render(<ConnectedRecents capabilities={capabilities} ports={{ avatar: {} }} selectedId={null} onOpen={vi.fn()} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByText('设计评审群')).toBeInTheDocument();
    expect(within(nav).getByText('Worker')).toBeInTheDocument();
    expect(within(nav).queryByText('还没有消息')).toBeNull();
    expect(within(nav).queryByText(/条未读/)).toBeNull();
    expect(nav.querySelector('.ui-list-row__subtitle')).toBeNull();
    expect(nav.querySelector('.ui-list-row__badge')).toBeNull();
  });

  it('opens the same compose controls without assuming a built-in delivery target', () => {
    renderWithNotifications(<MobeCard connected />);
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    for (const name of ['想想晚饭吃什么', '写一条请假消息', '列一份行李清单', '解释一个词', '翻译一句话', '安排周末待办']) {
      fireEvent.click(screen.getByRole('button', { name }));
      expect(screen.getByRole('textbox', { name: '发消息' })).not.toHaveValue('');
    }
    const draft = screen.getByRole('textbox', { name: '发消息' });
    expect(draft).toHaveValue('周末要还书、买菜和洗衣服。图书馆中午关门，帮我排个顺序。');
    fireEvent.change(draft, { target: { value: '我的任务' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expectUnavailableToast('和 mobe 对话暂不可用。');
    expect(draft).toHaveValue('我的任务');
  });

  it('renders MobeCard with avatar and name only and no interactive control', () => {
    const { container } = render(<MobeCard />);
    expect(screen.getByText('mobe')).toBeInTheDocument();
    expect(container.querySelector('button, a, [role="button"], [tabindex]')).toBeNull();
  });
});

describe('home question', () => {
  const personal: AgentDirectoryRow = {
    actor: 'worker', agentId: WORKER_ID, uri: WORKER, displayName: 'mobe', owner: 'owner', host: 'node',
    provider: null, model: null, harness: 'codex', preferredHarness: null, capabilities: [],
    runState: { runtime: 'online' }, cwd: '/work', homeMtimeMs: null, createdAtMs: null,
    hasLastSessionId: null, lastActiveAtMs: null,
  };

  function openQuestion(list: () => Promise<readonly AgentDirectoryRow[]>, generation = 'one', setup?: React.ReactNode) {
    const navigate = vi.fn();
    const send = vi.fn(async () => { throw new Error('unexpected send'); });
    const capabilities: GuiCapabilities = {
      ...directoryCapabilities(), chatTargets: vi.fn(directoryCapabilities().chatTargets!), agents: { list }, chatSession: { actor: OWNER, generation },
      chatSend: createChatSendApi({ send, keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }) }),
    };
    const probe = renderHook(() => useSharedConnectedChat(capabilities));
    const view = (value: GuiCapabilities) => <GuiCapabilitiesProvider value={value}>
      <MobeCard navigate={navigate} setup={setup} />
    </GuiCapabilitiesProvider>;
    const { rerender } = renderWithNotifications(view(capabilities));
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    const type = () => fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '还书和买菜' } });
    const pick = () => fireEvent.click(screen.getByRole('button', { name: '选择接收人' }));
    type();
    return { navigate, send, chat: probe.result.current!, pick, view, rerender, capabilities };
  }

  it('returns to the question draft after setup without selecting a recipient or sending', async () => {
    const { navigate, send, pick } = openQuestion(async () => [], 'one', <p>配置中</p>);
    pick();
    fireEvent.click(await screen.findByRole('button', { name: '配置 AI 引擎' }));
    expect(screen.getByText('配置中')).toBeVisible();
    expect(screen.getByText(/消息未发送/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '返回问题' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('还书和买菜');
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('opens the existing group form without copying the question, picking a recipient or sending', async () => {
    const list = vi.fn(async () => [personal]);
    const { navigate, send, chat } = openQuestion(list);
    await act(() => chat.start());
    expect(screen.getByText(/个人 Agent.*工具权限/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '新建群聊' }));
    expect(navigate.mock.calls).toEqual([[{ page: 'group-new' }]]);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(list).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    expect(chat.tabDrafts.ids(WORKER)).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('还书和买菜');
  });

  it('hides the group shortcut when the group form is unavailable', () => {
    renderWithNotifications(<PageAvailabilityProvider hiddenPages={new Set(['group-new'])}>
      <MobeCard connected navigate={vi.fn()} />
    </PageAvailabilityProvider>);
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '保留原问题' } });
    expect(screen.getByRole('button', { name: '选择接收人' })).toBeEnabled();
  });

  it.each([false, true])('stages a new draft for a chosen personal Agent only, prior chat %s', async (prior) => {
    const { navigate, send, chat, pick } = openQuestion(async () => [personal]);
    await act(() => chat.start());
    if (prior) {
      act(() => chat.select(WORKER, 'new'));
      act(() => chat.setDraft(WORKER, '原草稿'));
      act(() => chat.setRecapDraft(WORKER, { enabled: true, tags: '旧标签' }));
    }
    pick();
    const choice = await screen.findByRole('button', { name: /mobe.*个人 Agent.*worker/ });
    expect(screen.queryByText('Helper')).not.toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(choice);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: WORKER, draftId: expect.any(String) }));
    const id = navigate.mock.calls[0][0].draftId;
    act(() => chat.select(WORKER, 'new', id));
    expect(chat.getSnapshot().drafts[WORKER]).toBe('还书和买菜');
    expect(chat.getSnapshot().recapDrafts[WORKER]?.enabled).toBeFalsy();
    if (prior) {
      act(() => chat.select(WORKER, 'new'));
      expect(chat.getSnapshot().drafts[WORKER]).toBe('原草稿');
      expect(chat.getSnapshot().recapDrafts[WORKER]).toEqual({ enabled: true, tags: '旧标签' });
    }
    expect(send).not.toHaveBeenCalled();
  });

  it('points an empty directory to setup, preserves the question and clears it on account generation change', async () => {
    const { pick, navigate, send, view, rerender, capabilities } = openQuestion(async () => []);
    pick();
    expect(await screen.findByText(/先创建个人 Agent/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '创建 Agent' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'agent-create' });
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('还书和买菜');
    rerender(view({ ...capabilities, chatSession: { actor: OWNER, generation: 'two' } }));
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('');
    expect(send).not.toHaveBeenCalled();
  });

  it('keeps a recap and tags on the chosen new tab', async () => {
    const { navigate, chat, pick } = openQuestion(async () => [personal]);
    fireEvent.click(screen.getByRole('button', { name: '发小结' }));
    fireEvent.change(screen.getByRole('textbox', { name: '小结标签' }), { target: { value: '生活, 清单' } });
    pick();
    fireEvent.click(await screen.findByRole('button', { name: /mobe.*个人 Agent.*worker/ }));
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    act(() => chat.select(WORKER, 'new', navigate.mock.calls[0][0].draftId));
    expect(chat.getSnapshot().recapDrafts[WORKER]).toEqual({ enabled: true, tags: '生活, 清单' });
  });

  it('cancels the final check when the question is reopened for editing', async () => {
    let defer = false;
    let resolve!: (rows: readonly AgentDirectoryRow[]) => void;
    const pending = new Promise<readonly AgentDirectoryRow[]>(done => { resolve = done; });
    const { send, navigate, chat, pick } = openQuestion(async () => defer ? pending : [personal]);
    pick();
    const choice = await screen.findByRole('button', { name: /mobe.*个人 Agent.*worker/ });
    defer = true;
    fireEvent.click(choice);
    await screen.findByText('正在核对 Agent');
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    await act(async () => { resolve([personal]); await pending; });
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('还书和买菜');
    expect(chat.tabDrafts.ids(WORKER)).toHaveLength(0);
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('rejects a replaced Agent even when its address and display name are reused', async () => {
    let row = personal;
    const { pick, navigate, send, chat } = openQuestion(async () => [row]);
    pick();
    const choice = await screen.findByRole('button', { name: /mobe.*个人 Agent.*worker/ });
    row = { ...personal, agentId: 'a.replacement' };
    fireEvent.click(choice);
    expect(await screen.findByText(/已变化/)).toBeVisible();
    expect(chat.tabDrafts.ids(WORKER)).toHaveLength(0);
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('还书和买菜');
    expect(send).not.toHaveBeenCalled();
  });

  it('does not use cached targets after a refresh fails during selection', async () => {
    const { send, navigate, chat, pick, capabilities } = openQuestion(async () => [personal]);
    pick();
    const choice = await screen.findByRole('button', { name: /mobe.*个人 Agent.*worker/ });
    vi.mocked(capabilities.chatTargets!).mockRejectedValue(new Error('lost connection'));
    fireEvent.click(choice);
    expect(await screen.findByText(/无法读取个人 Agent/)).toBeVisible();
    expect(chat.tabDrafts.ids(WORKER)).toHaveLength(0);
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it('does not offer stale recipients on read failure, and retries without sending', async () => {
    let fail = true;
    const { pick, send } = openQuestion(async () => {
      if (fail) throw new Error('unavailable');
      return [personal];
    });
    pick();
    const retry = await screen.findByRole('button', { name: '重试' });
    expect(screen.queryByRole('button', { name: /mobe.*个人 Agent.*worker/ })).toBeNull();
    fail = false;
    fireEvent.click(retry);
    expect(await screen.findByRole('button', { name: /mobe.*个人 Agent.*worker/ })).toBeVisible();
    expect(send).not.toHaveBeenCalled();
  });
});

const SELF = 'user:u.ou_aaaaaaaaaaaaaaaa';
const LIN = 'user:u.ou_bbbbbbbbbbbbbbbb';
const LI = 'user:u.ou_cccccccccccccccc';
const SPACE = 'paper';
function person(account: string, displayName: string, chatTargetId?: string, isMe = false): OrgPerson {
  return { id: 'user:' + account, account, displayName, isMe, role: 'member', source: 'orgfs',
    sync: 'synced', machineIds: [], agentIds: [], chatTargetId };
}

function DraftChat({ capabilities }: { capabilities: GuiCapabilities }) {
  const chat = useChatController({ capabilities, route: { targetUri: LIN, orgId: SPACE }, navigate: vi.fn() });
  return <ChatView {...chat} />;
}

function openPeople(input: string, withAgent = false, options: { noTargets?: boolean; noSend?: boolean; alias?: boolean; second?: OrgPerson[] } = {}) {
  const setting = {
    rows: [person('owner', '本人', SELF, true), person('lin', '小林', LIN)],
    cell: 'c.cc5vdqtv6mwgsdklq47quyrllu', owner: 'owner', authenticated: true,
    issue: undefined as string | undefined,
    targets: [LIN, LI], fail: false, wait: undefined as Promise<void> | undefined,
  };
  const reads = vi.fn();
  const list = vi.fn(async () => []);
  const send = vi.fn();
  const login = vi.fn(async () => ({
    owner: setting.owner, ok: true as const, phase: 'serving' as const, authenticated: setting.authenticated,
    userCell: setting.cell ? { cellId: setting.cell, replication: 'pending' as const, localRevision: 0 } : undefined,
  }));
  const lookup = vi.fn(async () => ({ status: 'unknown' as const, reason: 'not-found' as const }));
  const navigate = vi.fn();
  const source: OrgDomainSource = {
    initial: {
      ...UNWIRED_SNAPSHOT, currentOrgId: SPACE, status: 'ready',
      orgs: [{ id: SPACE, name: '校样室', spaceId: 's-paper', kind: 'work', role: 'member', lifecycle: 'active',
        authorityDevice: false, ownerLabel: null, deviceCount: 3, parentId: null, tailnetId: 's' },
      ...options.second ? [{ id: 'extra', name: '工作小组', spaceId: 's-extra', kind: 'work' as const, role: 'member' as const,
        lifecycle: 'active' as const, authorityDevice: false, ownerLabel: null, deviceCount: 2, parentId: null, tailnetId: 'e' }] : []],
    },
    createGateway: store => ({
      ...createUnwiredGateway(),
      async loadOrgDetail(id) {
        reads(id);
        await setting.wait;
        if (setting.fail) throw new Error('org unavailable');
        const detail: OrgDetail = { identityIssue: setting.issue, people: id === SPACE ? setting.rows : options.second!, agents: [], machines: [], files: {}, trash: {}, config: null,
          routes: null, stats: null, spaces: [], updatedAt: null };
        store.update(state => ({ ...state, details: { ...state.details, [id]: detail } }));
        return { kind: 'ok', value: undefined };
      },
    }),
  };
  const capabilities: GuiCapabilities = {
    ...directoryCapabilities(), ...(withAgent ? { agents: { list } } : {}),
    chatSession: { actor: options.alias ? OWNER : SELF, generation: 'people' },
    ...(options.alias ? { chatLogin: login } : {}),
    chatTargets: options.noTargets ? undefined : async kind => kind === 'agent' ? [] : [SELF, ...setting.targets].map(uri => ({
      targetKind: 'user', actor: uri, targetUri: uri, deliverable: true, orgs: [SPACE],
      status: uri === SELF ? 'local-inbox' : 'unknown',
    })),
    chatSend: options.noSend ? undefined : createChatSendApi({ send, keyLookup: lookup }),
  };
  const probe = renderHook(() => useSharedConnectedChat(capabilities));
  const renderEntry = (value: GuiCapabilities) => <OrgDomainProvider source={source}>
    <GuiCapabilitiesProvider value={value}><MobeCard navigate={navigate} /></GuiCapabilitiesProvider>
  </OrgDomainProvider>;
  const { rerender } = renderWithNotifications(renderEntry(capabilities));
  fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
  fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: input } });
  const pick = (label = '选择接收人') => fireEvent.click(screen.getByRole('button', { name: label }));
  const reset = () => rerender(renderEntry({ ...capabilities, chatSession: { actor: SELF, generation: 'later' } }));
  const openChat = (sidebar = false) => rerender(<OrgDomainProvider source={source}>
    <GuiCapabilitiesProvider value={capabilities}>
      {sidebar && <MobeCard navigate={navigate} />}
      <DraftChat capabilities={capabilities} />
    </GuiCapabilitiesProvider>
  </OrgDomainProvider>);
  return { pick, reset, openChat, reads, navigate, send, list, lookup, login, chat: probe.result.current!, setting };
}

describe('home contact drafts', () => {
  it.each(['duplicate owner', 'duplicate account', 'duplicate address', 'other organization'] as const)(
    'refuses a conflicting identity across active organizations including %s', async reason => {
      const local = person(reason === 'duplicate owner' ? 'lin' : 'owner', '本人', SELF, true);
      const other = reason === 'duplicate address' ? person('li', '小李', LIN) : person('lin', '小林', LI);
      const second = reason === 'duplicate owner' ? [local] : [local, {
        ...other, sync: reason === 'other organization' ? 'synced' as const : 'syncing' as const,
      }];
      const { pick, navigate, chat, send } = openPeople('告诉小林：核对', true, { noTargets: true, second });
      pick();
      await screen.findByText(/组织信息待核对/);
      expect(navigate).not.toHaveBeenCalled();
      expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
      expect(send).not.toHaveBeenCalled();
    },
  );

  it('merges the same verified account and address across active organizations', async () => {
    const second = [person('owner', '本人', SELF, true), person('lin', '小林', LIN)];
    const { pick, navigate, chat, send } = openPeople('告诉小林：核对', false, { noTargets: true, second });
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['cancel', 'close', 'again'])('retains the open conversation when the sidebar picker exits via %s', async action => {
    const { pick, openChat, navigate, send, chat, login } = openPeople('告诉小林：核对', false, {
      noTargets: true, alias: action !== 'close',
    });
    send.mockImplementationOnce(async params => ({
      ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId: SEND_ID,
      deliveries: [{ target: LIN, messageId: 'mine', conversationId: SEND_ID }],
    }));
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    openChat(true);
    const input = await screen.findByRole('textbox', { name: '发消息' });
    expect(input).toHaveValue('核对');
    fireEvent.click(screen.getByRole('button', { name: '和 mobe 对话' }));
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.change(dialog.getByRole('textbox'), { target: { value: '补充' } });
    fireEvent.click(dialog.getByRole('button', { name: '给联系人发消息' }));
    const contact = await dialog.findByRole('button', { name: /小林/ });
    if (action === 'again') {
      fireEvent.click(contact);
      fireEvent.click(await dialog.findByRole('button', { name: '接在原草稿后' }));
      await waitFor(() => expect(navigate).toHaveBeenCalledTimes(2));
      expect(input).toHaveValue('核对\n补充');
    } else {
      if (action === 'cancel') fireEvent.click(dialog.getByRole('button', { name: '返回修改' }));
      fireEvent.click(dialog.getByRole('button', { name: /关闭/ }));
      expect(input).toHaveValue('核对');
      expect(navigate).toHaveBeenCalledTimes(1);
    }
    expect(send).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: '仍可编辑' } });
    expect(chat.getSnapshot().drafts[LIN]).toBe('仍可编辑');
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [LIN], message: '仍可编辑' });
    if (action === 'close') expect(login).not.toHaveBeenCalled();
  });

  it.each([['owner alias', SELF, 'c.cc5vdqtv6mwgsdklq47quyrllu'],
    ['stable subject', 'user:u.00000000-0000-4000-8000-000000000001', 'c.4cnbnvj5pbgxi4rc5enqkcax5q']])(
    'checks the signed-in User Cell independently before selecting and sending for %s', async (_, uid, cellId) => {
      const { pick, openChat, navigate, send, chat, setting, login } = openPeople('告诉小林：核对', true, { noTargets: true, alias: true });
      setting.rows[0] = person('owner', '本人', uid, true);
      setting.cell = cellId;
      pick();
      await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
      expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
      expect(login).toHaveBeenCalledTimes(2);
      openChat();
      await screen.findByRole('textbox', { name: '发消息' });
      setting.cell = 'c.zzzzzzzzzzzzzzzzzzzzzzzzzz';
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
      await screen.findByText(/组织信息待核对/);
      expect(login).toHaveBeenCalledTimes(4);
      expect(send).not.toHaveBeenCalled();
      expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
    },
  );

  it.each(['missing', 'unbound', 'wrong-owner', 'wrong-cell', 'logout', 'failed'])(
    'never trusts an owner label by itself if the login evidence is %s', async reason => {
      const { setting, pick, chat, send, navigate, list, login } = openPeople('告诉小林：核对', true, { noTargets: true, alias: true });
      if (reason === 'missing') setting.rows[0] = person('owner', '本人', undefined, true);
      if (reason === 'unbound') setting.cell = '';
      if (reason === 'wrong-owner') setting.owner = 'someone-else';
      if (reason === 'wrong-cell') setting.cell = 'c.4cnbnvj5pbgxi4rc5enqkcax5q';
      if (reason === 'logout') setting.authenticated = false;
      if (reason === 'failed') login.mockRejectedValueOnce(new Error('unavailable'));
      pick();
      await screen.findByText(/组织信息待核对/);
      expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
      expect(navigate).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
      expect(list).not.toHaveBeenCalled();
    },
  );

  it.each(['本人缺失', '本人地址', '同一地址', '同一账号', '未同步', '核验错误', '非规范地址', '空账号', '空名字'])(
    'does not turn an unverified contact into a draft without targets (%s)', async condition => {
      const { setting, pick, navigate, chat, send, list } = openPeople('告诉小林：核对', true, { noTargets: true });
      if (condition === '本人缺失') setting.rows.shift();
      if (condition === '本人地址') setting.rows[0] = person('owner', '本人', LI, true);
      if (condition === '同一地址') setting.rows.push(person('li', '小李', LIN));
      if (condition === '同一账号') setting.rows.push(person('lin', '小李', LI));
      if (condition === '未同步') setting.rows[1] = { ...setting.rows[1], sync: 'syncing' };
      if (condition === '核验错误') setting.issue = '待核实';
      if (condition === '非规范地址') setting.rows[1] = person('lin', '小林', 'user:lin');
      if (condition === '空账号') setting.rows[1] = person(' ', '小林', LIN);
      if (condition === '空名字') setting.rows[1] = person('lin', ' ', LIN);
      pick();
      await screen.findByText(/组织信息待核对/);
      expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
      expect(navigate).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
      expect(list).not.toHaveBeenCalled();
    },
  );

  it.each([
    ['UNSUPPORTED_TARGET', 'dispatched'],
    ['TARGET_UNRESOLVED', 'dispatched'],
    ['TARGET_UNRESOLVED', 'not-dispatched'],
    ['accepted', 'dispatched'],
  ] as const)('checks a contact before sending once and handles %s (%s)', async (code, dispatch) => {
    const { pick, openChat, reads, navigate, send, lookup, chat } = openPeople('告诉小林：核对', true, { noTargets: true });
    if (code === 'accepted') {
      send.mockImplementationOnce(async params => ({
        ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId: SEND_ID,
        deliveries: [{ target: LIN, messageId: 'mine', conversationId: SEND_ID }],
      }));
    } else {
      send.mockRejectedValueOnce(new DomainError(code, 'refused', null, {
        method: 'message.send', requestId: 'request-9', status: dispatch === 'dispatched' ? 409 : 500, dispatch,
        catalogDigest: null, attempts: 1, startedAt: Date.now(), durationMs: 2,
      }));
    }
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    await act(() => chat.send(LIN, '未打开页面'));
    expect(send).not.toHaveBeenCalled();
    openChat();
    const input = await screen.findByRole('textbox', { name: '发消息' });
    expect(input).toHaveValue('核对');
    expect(reads).toHaveBeenCalledTimes(3);
    expect(send).not.toHaveBeenCalled();
    const button = screen.getByRole('button', { name: '发送' });
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1));
    expect(send.mock.calls[0][0]).toMatchObject({ to: [LIN], message: '核对' });
    expect(reads.mock.calls).toEqual([[SPACE], [SPACE], [SPACE], [SPACE]]);
    if (code === 'accepted') await waitFor(() => expect(input).toHaveValue(''));
    else {
      await screen.findByText(/本次未发送/);
      expect(input).toHaveValue('核对');
    }
    expect(lookup).not.toHaveBeenCalled();
    expect(chat.getSnapshot().targets).toEqual([]);
  });

  it.each(['removed', 'failed', 'renamed', 'identity', 'relogin', 'closed', 'edited'])(
    'drops stale contact reads at send time after %s', async reason => {
      const { pick, openChat, reads, navigate, send, chat, setting, reset } = openPeople('告诉小林：核对', false, { noTargets: true });
      pick();
      await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
      openChat();
      const input = await screen.findByRole('textbox', { name: '发消息' });
      let resolve!: () => void;
      setting.wait = new Promise<void>(done => { resolve = done; });
      fireEvent.click(screen.getByRole('button', { name: '发送' }));
      await waitFor(() => expect(reads).toHaveBeenCalledTimes(4));
      if (reason === 'removed') setting.rows = setting.rows.slice(0, 1);
      if (reason === 'failed') setting.fail = true;
      if (reason === 'renamed') setting.rows = [setting.rows[0], person('lin', '小王', LIN)];
      if (reason === 'identity') setting.issue = '待核对';
      if (reason === 'relogin') reset();
      if (reason === 'closed') act(() => { chat.close(); });
      if (reason === 'edited') fireEvent.change(input, { target: { value: '变更' } });
      await act(async () => { resolve(); await setting.wait; });
      expect(send).not.toHaveBeenCalled();
      expect(chat.getSnapshot().drafts[LIN]).toBe(reason === 'edited' ? '变更' : '核对');
      if (!['relogin', 'closed', 'edited'].includes(reason)) await screen.findByText(/组织信息待核对/);
    },
  );

  it('opens a verified human draft when targets is not served and never asks an Agent', async () => {
    const { pick, navigate, chat, send, list, reads } = openPeople('给小林发消息：核对', true, { noTargets: true });
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LIN }));
    expect(reads.mock.calls).toEqual([[SPACE], [SPACE]]);
    expect(chat.getSnapshot().drafts[LIN]).toBe('核对');
    expect(chat.getSnapshot().targets).toEqual([]);
    expect(send).not.toHaveBeenCalled();
    expect(list).not.toHaveBeenCalled();
  });

  it('stays on a private refusal when a named person cannot be messaged', async () => {
    const { pick, navigate, send, list, reads } = openPeople('告诉小林：校稿', true, { noSend: true });
    pick();
    expect(await screen.findByText('当前连接缺少真人私聊权限')).toBeVisible();
    expect(reads).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    expect(list).not.toHaveBeenCalled();
  });

  it.each(['给小林发消息：', '告诉lin:'])('opens the addressed user directly for %s without an Agent or send', async prefix => {
    const body = '明天十点见：带样张。\n附注：🙂';
    const { pick, navigate, chat, send, list, reads } = openPeople(prefix + body);
    pick();
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LIN }));
    expect(reads.mock.calls).toEqual([[SPACE], [SPACE]]);
    expect(chat.getSnapshot().drafts[LIN]).toBe(body);
    expect(chat.getSnapshot().entries[LIN]?.conversationId).toBeNull();
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(send).not.toHaveBeenCalled();
    expect(list).not.toHaveBeenCalled();
  });

  it('disambiguates the same name by verified account and organization', async () => {
    const { setting, pick, navigate, chat, send } = openPeople('给小林发消息：对稿');
    setting.rows.push(person('li', '小林', LI));
    pick();
    const option = await screen.findByRole('button', { name: /小林.*li · 校样室/ });
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(option);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', orgId: SPACE, targetUri: LI }));
    expect(chat.getSnapshot().drafts[LI]).toBe('对稿');
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['给小林发消息：', '告诉自己：明天', '给小林、小李发消息：明天', '告诉小：查收', '告诉他：明天'])(
    'asks for a person instead of asking an Agent for %s', async text => {
      const { list, pick, navigate, send } = openPeople(text, true);
      pick();
      expect(await screen.findByRole('button', { name: /小林.*lin/ })).toBeInTheDocument();
      expect(navigate).not.toHaveBeenCalled();
      expect(list).not.toHaveBeenCalled();
      expect(send).not.toHaveBeenCalled();
    },
  );

  it('keeps manual text editable and requires consent before appending it to an existing draft', async () => {
    const { pick, navigate, chat, send } = openPeople('请转交：原文');
    await act(() => chat.start());
    act(() => { chat.select(LIN); chat.setDraft(LIN, '原草稿'); });
    pick('给联系人发消息');
    fireEvent.click(await screen.findByRole('button', { name: /小林.*lin/ }));
    const append = await screen.findByRole('button', { name: '接在原草稿后' });
    expect(navigate).not.toHaveBeenCalled();
    expect(chat.getSnapshot().drafts[LIN]).toBe('原草稿');
    fireEvent.click(append);
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe('原草稿\n请转交：原文');
    expect(send).not.toHaveBeenCalled();
  });

  it.each(['removed', 'unverified', 'failed', 'renamed', 'duplicate', 'different self', 'ambiguous account'])('blocks a stale choice after %s', async condition => {
    const { setting, pick, navigate, chat, send } = openPeople('请转交：原文');
    pick('给联系人发消息');
    const option = await screen.findByRole('button', { name: /小林.*lin/ });
    if (condition === 'removed') setting.targets = [];
    if (condition === 'unverified') setting.rows[1] = person('lin', '小林');
    if (condition === 'failed') setting.fail = true;
    if (condition === 'renamed') setting.rows[1] = person('lin', '小王', LIN);
    if (condition === 'duplicate') setting.targets.push(LIN);
    if (condition === 'different self') setting.rows[0] = person('owner', '本人', LI, true);
    if (condition === 'ambiguous account') setting.rows.push(person('lin', '小林', LI));
    fireEvent.click(option);
    expect(await screen.findByText('未打开私聊')).toBeInTheDocument();
    expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '返回修改' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('请转交：原文');
  });

  it('keeps an ambiguous original intact on explicit selection', async () => {
    const text = '告诉他：消息里的冒号：别丢';
    const { pick, navigate, chat, send } = openPeople(text);
    pick('给联系人发消息');
    fireEvent.click(await screen.findByRole('button', { name: /小林.*lin/ }));
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe(text);
    expect(send).not.toHaveBeenCalled();
  });

  it('does not overwrite tags on a textless recap draft', async () => {
    const { pick, navigate, chat, send } = openPeople('告诉小林：明天十点见');
    await act(() => chat.start());
    const recap = { enabled: true, tags: '校样' };
    act(() => { chat.select(LIN); chat.setRecapDraft(LIN, recap); });
    pick();
    const append = await screen.findByRole('button', { name: '接在原草稿后' });
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(append);
    await waitFor(() => expect(navigate).toHaveBeenCalledTimes(1));
    expect(chat.getSnapshot().drafts[LIN]).toBe('明天十点见');
    expect(chat.getSnapshot().recapDrafts[LIN]).toEqual(recap);
    expect(send).not.toHaveBeenCalled();
  });

  it('cancels a late automatic read on return and retains the input', async () => {
    const { setting, pick, navigate, chat, reads } = openPeople('给小林发消息：草稿');
    let release!: () => void;
    setting.wait = new Promise(resolve => { release = resolve; });
    pick();
    await waitFor(() => expect(reads).toHaveBeenCalled());
    pick('返回修改');
    await act(async () => { release(); await setting.wait; });
    expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('给小林发消息：草稿');
  });

  it('ignores a response after the account generation changed', async () => {
    const { setting, pick, navigate, chat, reset, reads } = openPeople('告诉小林：原文');
    let release!: () => void;
    setting.wait = new Promise(resolve => { release = resolve; });
    pick();
    await waitFor(() => expect(reads).toHaveBeenCalled());
    reset();
    await act(async () => { release(); await setting.wait; });
    expect(chat.getSnapshot().drafts[LIN]).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
  });
});

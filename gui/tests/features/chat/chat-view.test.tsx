/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §5.1, layer A):
 * - `ChatView` renders `{model, actions}` only: each state, and no control for an action that is undefined.
 * - `useChatController` on hand-written ports: the route opens a direct chat or a group, a direct send goes through
 *   the send port, an unsettled key offers lookup and abandon and never resends, a group post goes through the post
 *   port, older pages load, a failed first read offers a retry, and a `mobe://` reference navigates to the feed.
 * - (layer B) A group's @ list reads the members once, offers people and agents but not the reader, works from the
 *   keyboard, and sends the chosen ids; deleting `@Name` drops the mention. Quoting puts 回复 above the input,
 *   pre-selects the quoted agent and sends `replyTo`; a direct chat has neither. A quote, or the route's
 *   `focusMessageId`, finds its message across older pages or says it cannot.
 * - (layer G, 2026-12-09) From the deleted chat object facts: a direct chat whose target has no agent id offers no
 *   object panel; nothing is inferred from the address or the display name.
 * - jsdom evidence only; it proves neither the Contract Mock world, a real daemon nor a browser.
 */
import { renderWithNotifications, expectUnavailableToast } from '../../support/notify-harness';
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import {
  ChatView,
  prepareTrialChat,
  useSharedConnectedChat,
  ConnectedRecents,
  chatViewModel,
  useChatController,
  type ChatActions,
  type ChatSubjectModel,
} from '../../../src/features/chat';
import {
  createChatSendApi,
  type ChatSendParams,
  type ChatSendStorage,
  type GroupPostIntent,
  type GroupPostOutcome,
  type HistoryPage,
  type MessageReadApi,
} from '../../../src/features/chat-channels';
import type { GuiRoute, ObjectPanelSubject } from '../../../src/state/routes';

const OWNER = 'user:owner';
const WORKER = 'agent:owner:node:worker';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const SEND_ID = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOCUMENT = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const GROUP = 'g.cccccccccccccccccccccccccc';
const NOW = new Date(2026, 11, 9, 21, 0).getTime();

type Entry = HistoryPage['entries'][number];

function entry(id: string, from: string, to: string, text: string, conversationId = SEND_ID): Entry {
  return {
    kind: 'message', messageId: id, conversationId, from, to, intent: 'request',
    createdAtMs: NOW - 60_000, message: text, origin: {}, messageClass: 'interaction',
  };
}

function memory(initial: string | null = null) {
  let value = initial;
  const storage: ChatSendStorage = {
    getItem: () => value,
    setItem: (_name, next) => { value = next; },
    removeItem: () => { value = null; },
  };
  return { storage, read: () => value };
}

interface WorldOptions {
  readonly directHistory?: MessageReadApi['history'];
  readonly groupHistory?: (documentId: string, cursor?: string) => Promise<HistoryPage>;
  readonly storedKey?: string | null;
  readonly groupPost?: (intent: GroupPostIntent) => Promise<GroupPostOutcome>;
  readonly withSend?: boolean;
}

const RESEARCH_ID = 'a.researchaaaaaaaaaaaaaaaaaa';
const MEMBERS = [
  { memberId: OWNER, kind: 'user' as const, displayName: 'Owner', manager: true, joinedAtMs: NOW, addedBy: OWNER },
  { memberId: WORKER_ID, kind: 'agent' as const, displayName: 'Worker', manager: false, joinedAtMs: NOW, addedBy: OWNER },
  { memberId: RESEARCH_ID, kind: 'agent' as const, displayName: 'Research', manager: false, joinedAtMs: NOW, addedBy: OWNER },
  { memberId: 'user:zhou', kind: 'user' as const, displayName: '小周', manager: false, joinedAtMs: NOW, addedBy: OWNER },
];

function world(options: WorldOptions = {}) {
  const calls = { history: [] as string[], groupHistory: [] as (string | undefined)[], sent: [] as ChatSendParams[],
    posts: [] as GroupPostIntent[], getGroup: [] as string[] };
  const keyStore = memory(options.storedKey ?? null);
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [{ documentId: DOCUMENT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: NOW }],
      groups: [{ conversationId: GROUP, title: '项目群', memberCount: 3, lastMessageAtMs: NOW }],
      nextCursor: null, recordAvailable: true,
    }),
    history: async (documentId, cursor, mode) => {
      calls.history.push(documentId);
      if (options.directHistory) return options.directHistory(documentId, cursor, mode);
      return { entries: [entry('m-1', WORKER, OWNER, '看 mobe://share/abc。')], nextCursor: null, recordAvailable: true };
    },
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const send = createChatSendApi({
    send: async (params) => {
      calls.sent.push(params);
      return {
        ok: true, actingPrincipal: OWNER, operationId: params.idempotencyKey, conversationId: SEND_ID,
        messageId: 'm-sent', deliveries: [{ target: WORKER, messageId: 'm-sent', accepted: true, queued: false }],
      };
    },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage: keyStore.storage, randomBytes: () => new Uint8Array(32).fill(7) });
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => [{
      targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true,
      agentId: WORKER_ID, displayName: 'Worker', status: 'online',
    }],
    groupChatRead: {
      history: async (documentId, cursor) => {
        calls.groupHistory.push(cursor);
        if (options.groupHistory) return options.groupHistory(documentId, cursor);
        return { entries: [entry('g-1', WORKER_ID, GROUP, '群里好', GROUP)], nextCursor: null };
      },
    },
    groupPost: {
      post: async (intent) => {
        calls.posts.push(intent);
        if (options.groupPost) return options.groupPost(intent);
        return { status: 'accepted', operationKey: 'k', conversationId: GROUP, messageId: 'g-sent',
          duplicate: false, notice: '已发送' };
      },
    },
    groupAdmin: {
      createGroup: async () => { throw new Error('not used'); },
      getGroup: async (conversationId) => {
        calls.getGroup.push(conversationId);
        return { conversationId, title: '项目群', createdBy: OWNER, createdAtMs: NOW, members: MEMBERS, self: OWNER };
      },
      addMember: async () => { throw new Error('not used'); },
      removeMember: async () => { throw new Error('not used'); },
    },
    ...(options.withSend === false ? {} : { chatSend: send }),
    chatSession: { actor: OWNER, generation: 'one' },
  };
  return { capabilities, calls, keyStore };
}

function Harness({ capabilities, route, navigate, openPanel, recap, toast, readPorts, findConversation }: {
  readonly capabilities: GuiCapabilities;
  readonly route: { readonly conversationId?: string; readonly targetUri?: string; readonly focusMessageId?: string };
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
  readonly recap?: Parameters<typeof useChatController>[0]['recap'];
  readonly toast?: Parameters<typeof useChatController>[0]['toast'];
  readonly readPorts?: Parameters<typeof useChatController>[0]['readPorts'];
  readonly findConversation?: Parameters<typeof useChatController>[0]['findConversation'];
}) {
  const chat = useChatController({ capabilities, route, navigate, openPanel, recap, toast, readPorts, findConversation });
  return <ChatView {...chat} focusRequest={route} />;
}

function open(capabilities: GuiCapabilities, route: { conversationId?: string; targetUri?: string; focusMessageId?: string }) {
  const navigate = vi.fn();
  const openPanel = vi.fn();
  const view = render(<Harness capabilities={capabilities} route={route} navigate={navigate} openPanel={openPanel} />);
  return { ...view, navigate, openPanel };
}

describe('target entry into the connected chat', () => {
  it('opens only a verified Agent, preserves its draft, and never sends the trial', async () => {
    const { capabilities, calls } = world();
    const view = renderHook(() => useSharedConnectedChat(capabilities));
    const chat = view.result.current!;
    await waitFor(() => expect(chat.getSnapshot().status).toBe('ready'));
    await act(async () => {
      expect(await prepareTrialChat(chat, 'Worker')).toBeNull();
      expect(await prepareTrialChat(chat, WORKER_ID)).toBe(WORKER);
    });
    expect(chat.getSnapshot().drafts[WORKER]).toContain('今天');
    act(() => chat.setDraft(WORKER, '我自己的试聊'));
    await act(async () => { await prepareTrialChat(chat, WORKER_ID); });
    expect(chat.getSnapshot().drafts[WORKER]).toBe('我自己的试聊');
    expect(calls.sent).toEqual([]);
  });

  it('rechecks offline and online targets at each trial without clearing drafts or trusting a failed read', async () => {
    const { capabilities, calls } = world();
    let status = 'offline';
    const chatTargets: NonNullable<GuiCapabilities['chatTargets']> = async () => {
      if (status === 'failure') throw new Error('offline');
      return [{ targetKind: 'agent', targetUri: WORKER, actor: WORKER, agentId: WORKER_ID, deliverable: true, status }];
    };
    const changed = { ...capabilities, chatTargets };
    const chat = renderHook(() => useSharedConnectedChat(changed)).result.current!;
    await chat.start();
    expect(await prepareTrialChat(chat, WORKER_ID)).toBeNull();
    status = 'online';
    expect(await prepareTrialChat(chat, WORKER_ID)).toBe(WORKER);
    chat.setDraft(WORKER, '在这里接着写');
    status = 'failure';
    expect(await prepareTrialChat(chat, WORKER_ID)).toBeNull();
    status = 'offline';
    expect(await prepareTrialChat(chat, WORKER_ID)).toBeNull();
    status = 'online';
    expect(await prepareTrialChat(chat, WORKER_ID)).toBe(WORKER);
    expect(chat.getSnapshot().drafts[WORKER]).toBe('在这里接着写');
    expect(calls.sent).toEqual([]);
  });

  it('opens only the original Agent thread for an online named entry with no Agent id', async () => {
    const { capabilities, calls } = world();
    let endpoint = WORKER + '@review';
    const chatTargets: NonNullable<GuiCapabilities['chatTargets']> = async () => [
      { targetKind: 'agent', targetUri: WORKER, actor: WORKER, agentId: WORKER_ID, deliverable: true, status: 'offline' },
      { targetKind: 'agent', targetUri: endpoint, actor: endpoint, deliverable: true, status: 'online' },
    ];
    const changed = { ...capabilities, chatTargets };
    const chat = renderHook(() => useSharedConnectedChat(changed)).result.current!;
    const entry = { uri: WORKER, matches: (address: string) => address === WORKER + '@review' };
    await chat.start();
    const attempt = () => prepareTrialChat(chat, WORKER_ID, () => true, async () => entry);
    expect(await attempt()).toBe(WORKER);
    expect(Object.keys(chat.getSnapshot().drafts)).toEqual([WORKER]);
    endpoint = WORKER + '@other';
    expect(await attempt()).toBeNull();
    expect(await prepareTrialChat(chat, WORKER_ID, () => true, async () => null)).toBeNull();
    expect(calls.sent).toEqual([]);
  });

  it('rejects a stale published entry, even if the parent is online or the route changed during lookup', async () => {
    const { capabilities, calls } = world();
    const chat = renderHook(() => useSharedConnectedChat(capabilities)).result.current!;
    await chat.start();
    const entry = { uri: WORKER, matches: () => false };
    expect(await prepareTrialChat(chat, WORKER_ID, () => true, async () => entry)).toBeNull();
    expect(await prepareTrialChat(chat, WORKER_ID, () => true, async () => ({ uri: 'elsewhere', matches: () => true }))).toBeNull();
    let active = true;
    expect(await prepareTrialChat(chat, WORKER_ID, () => active, async () => {
      active = false;
      return { uri: WORKER, matches: () => true };
    })).toBeNull();
    expect(chat.getSnapshot().drafts).toEqual({});
    expect(calls.sent).toEqual([]);
  });

  it('opens the id returned by find even when the route target differs from the peer', async () => {
    const { capabilities, calls } = world();
    const navigate = vi.fn();
    const findConversation = vi.fn(async () => DOCUMENT);
    render(<Harness capabilities={capabilities} route={{ targetUri: WORKER_ID }} navigate={navigate} findConversation={findConversation} />);
    expect(await screen.findByRole('button', { name: 'mobe://share/abc' })).toBeInTheDocument();
    expect(findConversation).toHaveBeenCalledExactlyOnceWith(WORKER_ID);
    expect(calls.history).toContain(DOCUMENT);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: DOCUMENT });
  });

  it('does not open a locally matched older conversation when find returns null; a suggestion fills the draft only', async () => {
    const { capabilities, calls } = world();
    const findConversation = vi.fn(async () => null);
    render(<Harness capabilities={capabilities} route={{ targetUri: WORKER }} navigate={vi.fn()} findConversation={findConversation} />);
    expect(await screen.findByText('今天想和 Worker 做点什么？')).toBeInTheDocument();
    expect(calls.history).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: '帮我整理今天的待办' }));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('帮我整理今天的待办');
    expect(calls.sent).toEqual([]);
  });
});

describe('read markers in the connected chat', () => {
  it('waits for the history to be visible, then marks the last message only once', async () => {
    const { capabilities } = world();
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    let unreadCount = 2;
    const unread = vi.fn(async () => [{ conversationId: GROUP, lastReadMessageId: null, preview: null, unreadCount }]);
    const markRead = vi.fn(async (conversationId: string, throughMessageId: string) => {
      unreadCount = 0;
      return { conversationId, lastReadMessageId: throughMessageId, unreadCount };
    });
    const ports = { avatar: {}, unread, markRead };
    try {
      const { container } = render(<>
        <ConnectedRecents capabilities={capabilities} ports={ports} selectedId={GROUP} onOpen={vi.fn()} />
        <Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()} readPorts={ports} />
      </>);
      expect(await screen.findByText('群里好')).toBeInTheDocument();
      expect(await screen.findByText('2')).toBeInTheDocument();
      expect(markRead).not.toHaveBeenCalled();
      visibility.mockReturnValue('visible');
      fireEvent(document, new Event('visibilitychange'));
      await waitFor(() => expect(markRead).toHaveBeenCalledWith(GROUP, 'g-1'));
      await waitFor(() => expect(screen.queryByText('2')).toBeNull());
      expect(unread).toHaveBeenCalledTimes(2);
      fireEvent.scroll(container.querySelector('.chat-stream')!);
      fireEvent(document, new Event('visibilitychange'));
      expect(markRead).toHaveBeenCalledOnce();
    } finally {
      visibility.mockRestore();
    }
  });
});

describe('Recap in the connected chat', () => {
  it('opens an independent publication dialog from a single group message and from the composer', async () => {
    const setPublished = vi.fn();
    const { capabilities } = world({});
    render(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()}
      recap={{ setPublished }} />);
    fireEvent.click((await screen.findAllByRole('button', { name: '消息操作' }))[0]!);
    fireEvent.click(screen.getByRole('menuitem', { name: '引用到动态' }));
    const quoted = within(screen.getByRole('dialog'));
    expect(quoted.getByText('群里好')).toBeInTheDocument();
    fireEvent.change(quoted.getByRole('textbox', { name: '正文' }), { target: { value: '引用草稿' } });
    fireEvent.click(quoted.getByRole('button', { name: '取消' }));
    fireEvent.click(screen.getByRole('button', { name: '发动态' }));
    const blank = within(screen.getByRole('dialog'));
    expect(blank.queryByText('群里好')).toBeNull();
    expect(blank.getByRole('textbox', { name: '正文' })).toHaveValue('');
    expect(blank.getByRole('button', { name: '确认发布' })).toBeDisabled();
    expect(blank.getByText(/发布人/)).toHaveTextContent('Owner');
    expect(blank.getByText(/可见范围/)).toHaveTextContent('项目群');
    fireEvent.click(blank.getByRole('button', { name: '取消' }));
    fireEvent.click((await screen.findAllByRole('button', { name: '消息操作' }))[0]!);
    fireEvent.click(screen.getByRole('menuitem', { name: '引用到动态' }));
    expect(screen.getByRole('textbox', { name: '正文' })).toHaveValue('引用草稿');
    expect(setPublished).not.toHaveBeenCalled();
  });

  it('offers publication from the selected message operations dialog', async () => {
    const { capabilities } = world({});
    render(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()}
      recap={{ setPublished: vi.fn() }} />);
    fireEvent.click((await screen.findAllByRole('button', { name: '消息操作' }))[0]!);
    fireEvent.click(screen.getByRole('menuitem', { name: '引用到动态' }));
    expect(screen.getByRole('dialog', { name: '发动态' })).toBeInTheDocument();
  });

  function recapEntry(overrides: Record<string, unknown> = {}): Entry {
    return {
      kind: 'recap',
      messageId: 'b.recap1',
      blockId: 'b.recap1',
      conversationId: GROUP,
      from: WORKER_ID,
      author: WORKER_ID,
      to: GROUP,
      intent: 'reply',
      createdAtMs: NOW - 120_000,
      editedAtMs: NOW - 60_000,
      message: '会议要点',
      tags: ['会议'],
      published: false,
      origin: {},
      ...overrides,
    } as unknown as Entry;
  }

  it.each(['添加附件', '语音输入', '语音模式'])('reports %s without creating a message and never renders legacy 总结新消息', async label => {
    const { capabilities, calls } = world();
    renderWithNotifications(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()} recap={{}} />);
    await screen.findByText('群里好');
    expect(screen.queryByRole('button', { name: '总结新消息' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: label }));
    expectUnavailableToast(label + '暂不可用。');
    expect(calls.posts).toHaveLength(0);
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('');
  });

  it('renders a typed recap block inline from conversations.history with edited time and no legacy controls', async () => {
    const { capabilities } = world({
      groupHistory: async () => ({ entries: [recapEntry()], nextCursor: null }),
    });
    renderWithNotifications(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()} recap={{}} />);
    const card = await screen.findByRole('article', { name: 'Recap' });
    expect(within(card).getByText('会议要点')).toBeInTheDocument();
    expect(within(card).getByText('#会议')).toBeInTheDocument();
    expect(within(card).getByText(/编辑于/)).toBeInTheDocument();
    expect(within(card).queryByRole('button', { name: '重整小结' })).toBeNull();
    expect(within(card).queryByRole('button', { name: '发布接续动态' })).toBeNull();
    expect(within(card).queryByRole('button', { name: '编辑' })).toBeNull();
  });

  it.each([false, true])('only edits an unpublished recap (published=%s)', async published => {
    const editBlock = vi.fn(async (params: { conversationId: string; blockId: string; message?: string; tags?: readonly string[] }) => ({
      conversationId: params.conversationId,
      blockId: params.blockId,
      kind: 'recap' as const,
      message: params.message ?? '会议要点',
      tags: params.tags ? [...params.tags] : ['会议'],
      editedAtMs: NOW - 10_000,
    }));
    const { capabilities } = world({
      groupHistory: async () => ({
        entries: [recapEntry({ from: OWNER, author: OWNER, published })],
        nextCursor: null,
      }),
    });
    render(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()}
      recap={{ editBlock } as unknown as Parameters<typeof useChatController>[0]['recap']} />);
    const card = await screen.findByRole('article', { name: 'Recap' });
    if (published) {
      expect(within(card).queryByRole('button', { name: '编辑' })).toBeNull();
      expect(within(card).queryByRole('button', { name: '请求改稿' })).toBeNull();
      expect(editBlock).not.toHaveBeenCalled();
      return;
    }
    fireEvent.click(within(card).getByRole('button', { name: '编辑' }));
    fireEvent.change(within(card).getByLabelText('小结正文'), { target: { value: '更新后的会议要点' } });
    fireEvent.change(within(card).getByLabelText('标签'), { target: { value: '会议, 待办' } });
    fireEvent.click(within(card).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(editBlock).toHaveBeenCalledWith({
      conversationId: GROUP,
      blockId: 'b.recap1',
      message: '更新后的会议要点',
      tags: ['会议', '待办'],
      expectedEditedAtMs: NOW - 60_000,
    }));
    expect(await within(card).findByText('更新后的会议要点')).toBeInTheDocument();
    expect(within(card).getByText('#待办')).toBeInTheDocument();
    expect(editBlock).toHaveBeenCalledTimes(1);
  });

  it.each(['settled', 'pending'])('uses fresh group history after leaving a %s publication', async phase => {
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    const setPublished = vi.fn(async (params: { conversationId: string; blockId: string; published: boolean }) => {
      await pending;
      return {
        status: 'accepted' as const,
        value: { ...params, publishedBy: { id: OWNER, kind: 'user' as const, displayName: 'Owner' }, publishedAtMs: NOW },
      };
    });
    const recap = { setPublished } as unknown as Parameters<typeof useChatController>[0]['recap'];
    const { capabilities } = world({ groupHistory: async () => ({ entries: [recapEntry()], nextCursor: null }) });
    const open = () => render(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={vi.fn()} recap={recap} />);
    const first = open();
    const initial = await screen.findByRole('article', { name: 'Recap' });
    fireEvent.click(within(initial).getByRole('button', { name: '发布到动态' }));
    if (phase === 'settled') {
      await act(async () => { release(); });
      await within(initial).findByRole('button', { name: '查看动态' });
    }
    first.unmount();
    open();
    const reopened = await screen.findByRole('article', { name: 'Recap' });
    if (phase === 'pending') {
      expect(within(reopened).getByRole('button', { name: '发布到动态' })).toBeDisabled();
      await act(async () => { release(); });
    }
    expect(within(reopened).queryByRole('button', { name: '查看动态' })).toBeNull();
    expect(within(reopened).getByRole('button', { name: '发布到动态' })).toBeEnabled();
    expect(setPublished).toHaveBeenCalledTimes(1);
  });

  it('toggles publish and unpublish on a live recap block and links to feed by (conversationId, blockId)', async () => {
    const navigate = vi.fn();
    const toast = vi.fn();
    const setPublished = vi.fn(async (params: { conversationId: string; blockId: string; published: boolean }) => ({
      status: 'accepted' as const,
      value: {
        conversationId: params.conversationId,
        blockId: params.blockId,
        published: params.published,
        publishedBy: params.published ? { id: OWNER, kind: 'user' as const, displayName: 'Owner' } : null,
        publishedAtMs: params.published ? NOW : null,
      },
    }));
    const { capabilities } = world({
      groupHistory: async () => ({ entries: [recapEntry()], nextCursor: null }),
    });
    render(<Harness capabilities={capabilities} route={{ conversationId: GROUP }} navigate={navigate} toast={toast}
      recap={{ setPublished } as unknown as Parameters<typeof useChatController>[0]['recap']} />);
    const card = await screen.findByRole('article', { name: 'Recap' });
    fireEvent.click(within(card).getByRole('button', { name: '发布到动态' }));
    await waitFor(() => expect(setPublished).toHaveBeenCalledWith({
      conversationId: GROUP,
      blockId: 'b.recap1',
      published: true,
      expectedMessage: '会议要点',
      expectedTags: ['会议'],
      expectedEditedAtMs: NOW - 60_000,
      expectedPublishedAtMs: null,
      expectedPublishedVersionMs: null,

    }));
    const viewBtn = await within(card).findByRole('button', { name: '查看动态' });
    fireEvent.click(viewBtn);
    expect(navigate).toHaveBeenCalledWith({ page: 'feed', block: { conversationId: GROUP, blockId: 'b.recap1' } });
    fireEvent.click(within(card).getByRole('button', { name: '下架' }));
    expect(setPublished).toHaveBeenCalledTimes(1);
    const prompt = screen.getByRole('dialog');
    expect(prompt).toHaveTextContent('下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。');
    fireEvent.click(within(prompt).getByRole('button', { name: '取消' }));
    expect(setPublished).toHaveBeenCalledTimes(1);
    expect(within(card).getByRole('button', { name: '查看动态' })).toBeInTheDocument();
    fireEvent.click(within(card).getByRole('button', { name: '下架' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认下架' }));
    await waitFor(() => expect(setPublished).toHaveBeenCalledWith({
      conversationId: GROUP,
      blockId: 'b.recap1',
      published: false,
      expectedPublishedAtMs: NOW,
      expectedPublishedVersionMs: null,
    }));
    await waitFor(() => expect(within(card).queryByRole('button', { name: '查看动态' })).toBeNull());
  });
});

const NOOP: ChatActions = { onDraftChange: () => {}, onOpenReference: () => {} };
const SUBJECT: ChatSubjectModel = { kind: 'direct', id: DOCUMENT, title: 'Worker',
  avatar: { kind: 'agent', name: 'Worker' }, panel: { kind: 'agent', agentId: WORKER_ID } };

describe('ChatView renders its model', () => {
  function show(model: ReturnType<typeof chatViewModel>, actions: ChatActions = NOOP) {
    return render(<ChatView model={model} actions={actions} />);
  }

  it('keeps the subject avatar separate from the label and repeats it in an empty conversation', () => {
    const { container } = show(chatViewModel({
      subject: SUBJECT, now: NOW, composer: 'ready', history: { status: 'new', messages: [] },
    }), { ...NOOP, onOpenPanel: vi.fn() });
    const button = screen.getByRole('button', { name: '打开对象面板' });
    expect(button.querySelector('.ui-button__icon .ui-avatar')).toHaveStyle({ width: '28px' });
    expect(container.querySelector('.chat-starters .ui-avatar')).toHaveStyle({ width: '72px' });
  });

  it('offers one task-specific draft after a reply and lets the user skip it', () => {
    const onCreateAssistant = vi.fn();
    const model = chatViewModel({
      subject: SUBJECT, now: NOW, composer: 'ready', history: { status: 'ready', messages: [
        { id: 'ask', author: 'user', targetId: WORKER, text: '请整理待办' },
        { id: 'reply', author: 'assistant', targetId: WORKER, text: '先去还书' },
        { id: 'later', author: 'assistant', targetId: WORKER, text: '再买菜' },
      ] },
    });
    show(model, { ...NOOP, onCreateAssistant, assistantOwner: OWNER });
    expect(screen.getAllByText('创建待办助手')).toHaveLength(1);
    fireEvent.click(screen.getByText('创建待办助手'));
    expect(onCreateAssistant).toHaveBeenCalledWith('todo');
    fireEvent.click(screen.getByText('以后再说'));
    expect(screen.queryByText('创建待办助手')).toBeNull();
  });

  it('keeps the page root and names each state', () => {
    const { container, rerender } = show(chatViewModel({ subject: null, now: NOW }));
    expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'landing');
    expect(screen.getByText('选择一个对话')).toBeInTheDocument();
    rerender(<ChatView model={chatViewModel({ subject: SUBJECT, now: NOW, history: { status: 'loading', messages: [] } })} actions={NOOP} />);
    expect(screen.getByText('正在读取消息')).toBeInTheDocument();
    rerender(<ChatView model={chatViewModel({ subject: SUBJECT, now: NOW, history: { status: 'ready', messages: [] } })} actions={NOOP} />);
    expect(screen.getByText('还没有消息')).toBeInTheDocument();
  });

  it('draws no control whose action is undefined', () => {
    const model = chatViewModel({
      subject: SUBJECT, now: NOW, composer: 'ready', draft: '在吗',
      history: { status: 'ready', canLoadOlder: true, messages: [
        { id: 'a', targetId: WORKER, author: 'assistant', text: 'hi' }] },
      recovery: { notice: '还有一个未结算的操作键' },
    });
    show(model);
    expect(screen.queryByRole('button', { name: '加载更多消息' })).toBeNull();
    expect(screen.queryByRole('button', { name: /^回复：/ })).toBeNull();
    expect(screen.queryByRole('button', { name: '打开对象面板' })).toBeNull();
    expect(screen.queryByRole('button', { name: '查询原消息结果' })).toBeNull();
    expect(screen.queryByRole('button', { name: '放弃该操作键' })).toBeNull();
    expect(screen.queryByRole('button', { name: '发送' })).toBeNull();
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveAttribute('placeholder', '给 Worker 发消息');
  });

  it('shows the retry of a failed first read only with its action', () => {
    const model = chatViewModel({ subject: SUBJECT, now: NOW, history: { status: 'error', error: '拒绝', messages: [] } });
    const onRetryRead = vi.fn();
    show(model, { ...NOOP, onRetryRead });
    expect(screen.getByText('拒绝')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /重试/ }));
    expect(onRetryRead).toHaveBeenCalledTimes(1);
  });

  it('closes the input of a read-only conversation and says why', () => {
    show(chatViewModel({ subject: SUBJECT, now: NOW, composer: 'readonly', history: { status: 'ready', messages: [] } }));
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.getByText('当前连接不能发消息，只能查看。')).toBeInTheDocument();
  });

  it('keeps an unknown group post on the page until dismissed', () => {
    const onDismissUnknown = vi.fn();
    show(chatViewModel({ subject: { ...SUBJECT, kind: 'group' }, now: NOW, composer: 'ready',
      history: { status: 'ready', messages: [] }, operation: { status: 'unknown', error: '结果未知，请勿重发' } }),
    { ...NOOP, onDismissUnknown });
    expect(screen.getByText('结果未知，请勿重发')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    expect(onDismissUnknown).toHaveBeenCalledTimes(1);
  });

  it('disables the send button while a send is pending and while a group post result is unknown', () => {
    const onSend = vi.fn();
    const actions = { ...NOOP, onSend };
    const base = { subject: SUBJECT, now: NOW, composer: 'ready' as const, draft: '在吗',
      history: { status: 'ready' as const, messages: [] } };
    const { rerender } = show(chatViewModel({ ...base, operation: { status: 'in-flight' } }), actions);
    const pending = screen.getByRole('button', { name: '发送中' });
    expect(pending).toBeDisabled();
    fireEvent.click(pending);
    rerender(<ChatView model={chatViewModel({ ...base, subject: { ...SUBJECT, kind: 'group' },
      operation: { status: 'unknown', error: '结果未知，请勿重发' } })} actions={actions} />);
    const unknownGroup = screen.getByRole('button', { name: '发送' });
    expect(unknownGroup).toBeDisabled();
    fireEvent.click(unknownGroup);
    expect(onSend).not.toHaveBeenCalled();
    rerender(<ChatView model={chatViewModel({ ...base, operation: { status: 'unknown', error: '结果未知' } })}
      actions={actions} />);
    const unknownDirect = screen.getByRole('button', { name: '发送' });
    expect(unknownDirect).toBeEnabled();
    fireEvent.click(unknownDirect);
    expect(onSend).toHaveBeenCalledWith('在吗');
  });
});

describe('useChatController', () => {
  it('does not reuse the default conversation when an old draft route has expired', async () => {
    const { capabilities, calls } = world();
    const route = { targetUri: WORKER, draftId: 'expired' };
    open(capabilities, route);
    expect(await screen.findByText('这份对话草稿已失效，请从对象重新打开。')).toBeVisible();
    expect(screen.queryByRole('textbox')).toBeNull();
    expect(calls.history).toHaveLength(0);
  });

  it('keeps new Agent conversations separate from the default conversation and preserves drafts', async () => {
    const { capabilities, calls } = world();
    const { navigate, rerender } = open(capabilities, { conversationId: DOCUMENT });
    const first = await screen.findByRole('tab', { name: /Worker/ });
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '原草稿' } });
    fireEvent.click(screen.getByRole('button', { name: '与 Worker 新建对话' }));
    const fresh = navigate.mock.lastCall![0];
    expect(fresh).toMatchObject({ page: 'chat', targetUri: WORKER, draftId: expect.any(String) });
    rerender(<Harness capabilities={capabilities} route={fresh} navigate={navigate} />);
    await waitFor(() => expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue(''));
    expect(screen.getByRole('tab', { selected: true })).toHaveTextContent('Worker');
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '另一份' } });
    fireEvent.click(screen.getByRole('tab', { name: first.textContent! }));
    expect(navigate).toHaveBeenLastCalledWith({ page: 'chat', conversationId: DOCUMENT });
    rerender(<Harness capabilities={capabilities} route={{ conversationId: DOCUMENT }} navigate={navigate} />);
    await waitFor(() => expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('原草稿'));
    fireEvent.click(screen.getByRole('tab', { name: /新对话/ }));
    rerender(<Harness capabilities={capabilities} route={navigate.mock.lastCall![0]} navigate={navigate} />);
    await waitFor(() => expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('另一份'));
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.sent[0]).toMatchObject({ to: [WORKER], conversationId: fresh.draftId, message: '另一份' }));
    expect(fresh.draftId).not.toEqual(SEND_ID);
  });

  it('F14.01 #3440 rejects a duplicate in the current group and accepts the corrected title', () => {
    const subject: ChatSubjectModel = { kind: 'group', id: GROUP, title: '项目群',
      avatar: { kind: 'group', name: '项目群', members: [] }, panel: null };
    const model = chatViewModel({ subject, now: NOW });
    const create = vi.fn(() => new Promise<boolean>(() => {}));
    render(<ChatView model={model} actions={{ onOpenReference: vi.fn(), onDraftChange: vi.fn(),
      tabs: { items: [{ id: GROUP, label: subject.title }], selected: GROUP, select: vi.fn(), create } }} />);
    fireEvent.click(screen.getByRole('button', { name: '在 项目群 新建对话' }));
    expect(screen.getByRole('button', { name: '创建对话' })).toBeDisabled();
    const field = screen.getByRole('textbox', { name: '对话标题' });
    fireEvent.change(field, { target: { value: '  项目群  ' } });
    fireEvent.click(screen.getByRole('button', { name: '创建对话' }));
    expect(create).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('同名');
    expect(field).toHaveValue('  项目群  ');
    fireEvent.change(field, { target: { value: '  进度  ' } });
    fireEvent.click(screen.getByRole('button', { name: '创建对话' }));
    expect(create).toHaveBeenCalledWith('进度');
  });

  it('does not create a second group when the group has no conversation API', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: GROUP });
    expect(await screen.findByRole('tab', { name: /项目群/ })).toBeVisible();
    expect(screen.getByRole('button', { name: /在 项目群 新建对话/ })).toBeDisabled();
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
    expect(screen.getByText('待实现')).toBeVisible();
    expect(calls.posts).toHaveLength(0);
  });

  it('F10.03 #3450 hides the permanent refresh shortcut and pairing help', async () => {
    const { capabilities } = world();
    const { navigate, rerender } = open(capabilities, { conversationId: DOCUMENT });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toBeVisible();
    expect(screen.queryByRole('button', { name: '刷新消息' })).toBeNull();
    expect(screen.queryByRole('button', { name: '跨设备记录' })).toBeNull();
    expect(document.body).not.toHaveTextContent('配对');
    rerender(<Harness capabilities={capabilities} navigate={navigate} route={{ conversationId: GROUP }} />);
    expect(await screen.findByRole('tab', { name: /项目群/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: '跨设备记录' })).toBeNull();
    expect(document.body).not.toHaveTextContent('配对');
  });

  it('F15.03 #3449 #3461 keeps the same avatar and hides group creation for unrelated replies', async () => {
    const { capabilities } = world({ directHistory: async () => ({
      entries: [entry('a', OWNER, WORKER, '整理资料'), entry('b', WORKER, OWNER, '已整理')],
      nextCursor: null, recordAvailable: true,
    }) });
    open(capabilities, { conversationId: DOCUMENT });
    await screen.findByText('已整理');
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
    expect(document.querySelector('.chat-view__subject .ui-avatar')).toBeInTheDocument();
    expect(document.querySelector('.chat-view__subject .ui-avatar')?.outerHTML)
      .toEqual(document.querySelector('.chat-message__avatar .ui-avatar')?.outerHTML);
  });

  it('F12.01 F15.03 #3463 keeps edits in the composer and offers manual group creation under the answer', async () => {
    const { capabilities, calls } = world({ directHistory: async () => ({
      entries: [entry('m-0', OWNER, WORKER, '请帮我建群'), entry('m-1', WORKER, OWNER, '没有权限执行此操作。')], nextCursor: null, recordAvailable: true,
    }) });
    const { navigate, rerender } = open(capabilities, { conversationId: DOCUMENT });
    expect(await screen.findByText('没有权限执行此操作。')).toBeVisible();
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '保留在这里' } });
    const action = screen.getByRole('button', { name: '新建群聊' });
    expect(action.closest('[data-message-id]')).toHaveAttribute('data-message-id', 'm-1');
    fireEvent.click(action);
    expect(navigate.mock.calls).toEqual([[{ page: 'group-new' }]]);
    expect(input).toHaveValue('保留在这里');
    expect(fireEvent.keyDown(action, { key: 'Backspace' })).toBe(false);
    expect(fireEvent.keyDown(input, { key: 'Backspace' })).toBe(true);
    expect(input).toHaveValue('保留在这里');
    expect([...calls.sent, ...calls.posts]).toHaveLength(0);
    rerender(<Harness capabilities={{ ...capabilities, groupAdmin: undefined }} navigate={navigate} route={{ conversationId: DOCUMENT }} />);
    expect(screen.queryByRole('button', { name: '新建群聊' })).toBeNull();
  });

  it('offers no object panel for a target without an agent id instead of inferring one from the address', async () => {
    const { capabilities } = world();
    const anonymous: GuiCapabilities = { ...capabilities, chatTargets: async () => [{
      targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true, displayName: 'Worker', status: 'online',
    }] };
    const { openPanel } = open(anonymous, { conversationId: DOCUMENT });
    expect(await screen.findByRole('button', { name: 'mobe://share/abc' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开对象面板' })).toBeNull();
    expect(openPanel).not.toHaveBeenCalled();
  });

  it('opens the direct chat the route names and sends through the send port', async () => {
    const { capabilities, calls } = world();
    const { openPanel, navigate } = open(capabilities, { conversationId: DOCUMENT });
    expect(await screen.findByRole('button', { name: 'mobe://share/abc' })).toBeInTheDocument();
    expect(calls.history).toContain(DOCUMENT);
    fireEvent.click(screen.getByRole('button', { name: '打开对象面板' }));
    expect(openPanel).toHaveBeenCalledWith({ kind: 'agent', agentId: WORKER_ID });
    fireEvent.click(screen.getByRole('button', { name: 'mobe://share/abc' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'feed', shareLink: 'mobe://share/abc' });
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '你好' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(calls.sent).toHaveLength(1));
    expect(calls.sent[0]).toMatchObject({ to: [WORKER], message: '你好', conversationId: SEND_ID });
    expect(screen.queryByRole('button', { name: /^回复：/ })).toBeNull();
  });

  it('offers only lookup and abandon for an unsettled key and never resends', async () => {
    const key = 'k'.repeat(43);
    const { capabilities, calls, keyStore } = world({ storedKey: key });
    open(capabilities, { conversationId: DOCUMENT });
    const lookup = await screen.findByRole('button', { name: '查询原消息结果' });
    fireEvent.click(lookup);
    await waitFor(() => expect(screen.getByRole('button', { name: '放弃该操作键' })).toBeEnabled());
    expect(calls.sent).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: '放弃该操作键' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: '查询原消息结果' })).toBeNull());
    expect(calls.sent).toEqual([]);
    expect(keyStore.read()).toBeNull();
  });

  it('opens a group, names its authors and posts through the post port', async () => {
    const { capabilities, calls } = world();
    const { container } = open(capabilities, { conversationId: GROUP });
    expect(await screen.findByText('群里好')).toBeInTheDocument();
    expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-kind', 'group');
    const input = screen.getByRole('textbox', { name: '发消息' });
    expect(input).toHaveAttribute('placeholder', '给 项目群 发消息，@ 提及成员');
    fireEvent.change(input, { target: { value: '收到' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.posts).toEqual([expect.objectContaining({ conversationId: GROUP, message: '收到' })]));
  });

  it('loads an older group page from the keyboard button', async () => {
    const { capabilities, calls } = world({
      groupHistory: async (_id, cursor) => cursor
        ? { entries: [entry('g-0', WORKER_ID, GROUP, '更早的', GROUP)], nextCursor: null }
        : { entries: [entry('g-1', WORKER_ID, GROUP, '最新的', GROUP)], nextCursor: 'older-1' },
    });
    open(capabilities, { conversationId: GROUP });
    fireEvent.click(await screen.findByRole('button', { name: '加载更多消息' }));
    expect(await screen.findByText('更早的')).toBeInTheDocument();
    expect(calls.groupHistory).toContain('older-1');
  });

  it('offers a retry when the first read fails and reads again', async () => {
    let fail = true;
    const { capabilities, calls } = world({
      directHistory: async () => {
        if (fail) throw Object.assign(new Error('history refused'), { code: 'UPSTREAM_UNAVAILABLE' });
        return { entries: [entry('m-2', WORKER, OWNER, '恢复了')], nextCursor: null, recordAvailable: true };
      },
    });
    open(capabilities, { conversationId: DOCUMENT });
    const retry = await screen.findByRole('button', { name: /重试/ });
    fail = false;
    fireEvent.click(retry);
    expect(await screen.findByText('恢复了')).toBeInTheDocument();
    expect(calls.history.length).toBeGreaterThanOrEqual(2);
  });

  it('has no input without the send port', async () => {
    const { capabilities } = world({ withSend: false });
    open(capabilities, { conversationId: DOCUMENT });
    expect(await screen.findByRole('button', { name: 'mobe://share/abc' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('shows the landing for the bare chat route and the empty state for a target without a conversation', async () => {
    const { capabilities } = world();
    const landing = open(capabilities, {});
    expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
    landing.unmount();
    const fresh = world();
    const extra = { ...fresh.capabilities, chatTargets: async () => [
      { targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true, agentId: WORKER_ID, displayName: 'Worker' },
      { targetKind: 'agent', targetUri: 'agent:owner:node:helper', actor: 'agent:owner:node:helper', deliverable: true,
        displayName: 'Helper' },
    ] } as GuiCapabilities;
    const target = open(extra, { targetUri: 'agent:owner:node:helper' });
    const page = await waitFor(() => {
      const root = target.container.querySelector('[data-page="chat"]');
      expect(root).toHaveAttribute('data-chat-status', 'empty');
      return root as HTMLElement;
    });
    expect(within(page).getByText('今天想和 Helper 做点什么？')).toBeInTheDocument();
    expect(target.navigate).not.toHaveBeenCalled();
  });

  it('mentions a member from the @ list and sends the chosen id', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: GROUP });
    await screen.findByText('群里好');
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@' } });
    const list = await screen.findByRole('listbox', { name: '可提及的成员' });
    expect(await within(list).findByRole('option', { name: '提及 小周，人' })).toBeInTheDocument();
    expect(within(list).getAllByRole('option').map(option => option.getAttribute('aria-label')))
      .toEqual(['提及 Worker，Agent', '提及 Research，Agent', '提及 小周，人']);
    expect(screen.getByText('提及成员')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: '@re' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input).toHaveValue('@Research ');
    expect(screen.queryByRole('listbox', { name: '可提及的成员' })).toBeNull();
    fireEvent.change(input, { target: { value: '@Research 对比一下' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(calls.posts).toEqual([
      expect.objectContaining({ message: '@Research 对比一下', mentions: [RESEARCH_ID] }),
    ]));
    expect(calls.getGroup).toEqual([GROUP]);
  });

  it('moves through the @ list with the arrows, closes it with Esc and drops a deleted mention', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: GROUP });
    await screen.findByText('群里好');
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '@' } });
    await screen.findByRole('option', { name: '提及 Worker，Agent' });
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(screen.getByRole('option', { name: '提及 Research，Agent' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    expect(screen.getByRole('option', { name: '提及 小周，人' })).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();
    fireEvent.change(input, { target: { value: '' } });
    fireEvent.change(input, { target: { value: '@' } });
    fireEvent.click(await screen.findByRole('option', { name: '提及 Worker，Agent' }));
    expect(input).toHaveValue('@Worker ');
    fireEvent.change(input, { target: { value: '算了' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.posts).toHaveLength(1));
    expect(calls.posts[0]).not.toHaveProperty('mentions');
  });

  it('quotes a group message above the input, mentions its agent and sends replyTo', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: GROUP });
    fireEvent.click(await screen.findByRole('button', { name: '回复：群里好' }));
    const chip = screen.getByRole('group', { name: '回复 Worker' });
    expect(within(chip).getByText('群里好')).toBeInTheDocument();
    const input = screen.getByRole('textbox', { name: '发消息' });
    expect(input).toHaveValue('@Worker ');
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: '@Worker 好的' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.posts).toEqual([
      expect.objectContaining({ message: '@Worker 好的', replyTo: 'g-1', mentions: [WORKER_ID] }),
    ]));
    await waitFor(() => expect(screen.queryByRole('group', { name: '回复 Worker' })).toBeNull());
  });

  it('cancels a quote', async () => {
    const { capabilities } = world();
    open(capabilities, { conversationId: GROUP });
    fireEvent.click(await screen.findByRole('button', { name: '回复：群里好' }));
    fireEvent.click(screen.getByRole('button', { name: '取消引用' }));
    expect(screen.queryByRole('group', { name: '回复 Worker' })).toBeNull();
  });

  it('has no quote and no @ list in a direct chat', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: DOCUMENT });
    await screen.findByRole('button', { name: 'mobe://share/abc' });
    expect(screen.queryByRole('button', { name: /^回复/ })).toBeNull();
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '@' } });
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(calls.getGroup).toEqual([]);
  });

  it('finds a quoted message on an older page and highlights it', async () => {
    const quoted = { ...entry('g-1', OWNER, GROUP, '答复', GROUP),
      replyTo: { messageId: 'g-0', from: WORKER_ID, excerpt: '更早的' } };
    const { capabilities, calls } = world({
      groupHistory: async (_id, cursor) => cursor
        ? { entries: [entry('g-0', WORKER_ID, GROUP, '更早的', GROUP)], nextCursor: null }
        : { entries: [quoted], nextCursor: 'older-1' },
    });
    const { container } = open(capabilities, { conversationId: GROUP });
    fireEvent.click(await screen.findByRole('button', { name: '查看原消息：Worker' }));
    await waitFor(() => expect(container.querySelector('[data-message-id="g-0"]'))
      .toHaveClass('chat-message--highlight'));
    expect(calls.groupHistory).toContain('older-1');
    expect(screen.queryByText('找不到这条消息')).toBeNull();
  });

  it('says in place when the quoted message cannot be found', async () => {
    const quoted = { ...entry('g-1', OWNER, GROUP, '答复', GROUP),
      replyTo: { messageId: 'gone', from: WORKER_ID, excerpt: '删了' } };
    const { capabilities } = world({ groupHistory: async () => ({ entries: [quoted], nextCursor: null }) });
    open(capabilities, { conversationId: GROUP });
    fireEvent.click(await screen.findByRole('button', { name: '查看原消息：Worker' }));
    expect(await screen.findByText('找不到这条消息')).toBeInTheDocument();
  });

  it.each(['short', 'padding', 'outside'])('F13.02 #3443 同群重复定位并按定位后的可见范围标记已读 %s', async mode => {
    const short = mode !== 'outside';
    const { capabilities } = world({ groupHistory: async () => ({
      entries: [entry('g-0', WORKER_ID, GROUP, '早期消息', GROUP), entry('g-1', WORKER_ID, GROUP, '最近消息', GROUP)],
      nextCursor: null,
    }) });
    const markRead = vi.fn(async (conversationId: string, throughMessageId: string) => ({
      conversationId, lastReadMessageId: throughMessageId, unreadCount: 0,
    }));
    const ports = { avatar: {}, unread: async () => [], markRead };
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
    const scroll = vi.fn(function(this: HTMLElement) {
      const stream = this.closest<HTMLElement>('.chat-stream');
      if (!stream) return;
      Object.defineProperties(stream, {
        clientHeight: { configurable: true, value: 400 },
        scrollHeight: { configurable: true, value: mode === 'padding' ? 425 : short ? 400 : 1400 },
      });
      const latest = stream.querySelector<HTMLElement>('[data-message-id="g-1"]')!;
      stream.getBoundingClientRect = () => new DOMRect(0, 100, 360, 400);
      latest.getBoundingClientRect = () => new DOMRect(0, (short ? 455 : 1455) - stream.scrollTop, 320, 40);
      stream.scrollTop = 0;
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll });
    try {
      const page = () => <Harness capabilities={capabilities} route={{ conversationId: GROUP, focusMessageId: 'g-0' }}
        navigate={vi.fn()} readPorts={ports} />;
      const view = render(page());
      const row = (await screen.findByText('早期消息')).closest('[data-message-id]')!;
      await waitFor(() => expect(row).toHaveClass('chat-message--highlight'));
      if (short) await waitFor(() => expect(markRead).toHaveBeenCalledWith(GROUP, 'g-1'));
      else expect(markRead).not.toHaveBeenCalled();
      const stream = view.container.querySelector<HTMLElement>('.chat-stream')!;
      stream.scrollTop = short ? 0 : 500;
      fireEvent.scroll(stream);
      view.rerender(page());
      await waitFor(() => expect(scroll.mock.contexts.filter(node => node === row)).toHaveLength(2));
      expect(row).toHaveClass('chat-message--highlight');
      expect(stream.scrollTop).toBe(0);
      if (!short) {
        expect(markRead).not.toHaveBeenCalled();
        stream.scrollTop = 1000;
        fireEvent.scroll(stream);
        await waitFor(() => expect(markRead).toHaveBeenCalledWith(GROUP, 'g-1'));
      }
    } finally {
      if (original) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
      else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
    }
  });

  it('finds the message the route asks for', async () => {
    const { capabilities } = world({
      groupHistory: async (_id, cursor) => cursor
        ? { entries: [entry('g-0', WORKER_ID, GROUP, '更早的', GROUP)], nextCursor: null }
        : { entries: [entry('g-1', WORKER_ID, GROUP, '最新的', GROUP)], nextCursor: 'older-1' },
    });
    const view = open(capabilities, { conversationId: GROUP, focusMessageId: 'g-0' });
    await waitFor(() => expect(view.container.querySelector('[data-message-id="g-0"]'))
      .toHaveClass('chat-message--highlight'));
    expect(view.navigate).not.toHaveBeenCalled();
  });

  it.each([DOCUMENT, GROUP])('keeps recap content, mode and raw tags together when leaving %s', async (conversationId) => {
    const { capabilities, calls } = world();
    const other = conversationId === GROUP ? DOCUMENT : GROUP;
    const editor = () => screen.getByRole('textbox', { name: '发消息' });
    const mode = () => screen.getByRole('button', { name: '发小结' });
    const tags = () => screen.getByRole('textbox', { name: '小结标签' });
    const visit = async (id: string) => {
      const view = open(capabilities, { conversationId: id });
      await screen.findByRole('button', { name: '发小结' });
      return view;
    };
    const first = await visit(conversationId);
    fireEvent.click(mode());
    fireEvent.change(tags(), { target: { value: '版本,  交付 ' } });
    fireEvent.change(editor(), { target: { value: '原会话草稿' } });
    first.unmount();
    const second = await visit(other);
    expect(editor()).toHaveValue('');
    expect(mode()).toHaveAttribute('aria-pressed', 'false');
    fireEvent.change(editor(), { target: { value: '另一会话' } });
    second.unmount();
    const back = await visit(conversationId);
    expect(editor()).toHaveValue('原会话草稿');
    expect(mode()).toHaveAttribute('aria-pressed', 'true');
    expect(tags()).toHaveValue('版本,  交付 ');
    expect(calls.sent).toHaveLength(0);
    expect(calls.posts).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(mode()).toHaveAttribute('aria-pressed', 'false'));
    expect(conversationId === GROUP ? calls.posts : calls.sent).toEqual([
      expect.objectContaining({ kind: 'recap', tags: ['版本', '交付'] }),
    ]);
    back.unmount();
    await visit(other);
    expect(editor()).toHaveValue('另一会话');
    expect(mode()).toHaveAttribute('aria-pressed', 'false');
  });

  it('retains the entire recap draft when group posting is refused', async () => {
    const { capabilities, calls } = world({
      groupPost: async () => ({
        status: 'refused', operationKey: 'k', reason: 'dispatch-refused', code: 'FORBIDDEN', notice: '拒绝发送',
      }),
    });
    open(capabilities, { conversationId: GROUP });
    await screen.findByText('群里好');
    fireEvent.click(screen.getByRole('button', { name: '发小结' }));
    fireEvent.change(screen.getByRole('textbox', { name: '小结标签' }), { target: { value: 'keep' } });
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '被拒绝' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.posts).toHaveLength(1));
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('被拒绝');
    expect(screen.getByRole('button', { name: '发小结' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('textbox', { name: '小结标签' })).toHaveValue('keep');
  });

  it('keeps a new group recap written while the previous post was in flight', async () => {
    let accept!: (outcome: GroupPostOutcome) => void;
    const { capabilities, calls } = world({
      groupPost: () => new Promise(resolve => { accept = resolve; }),
    });
    open(capabilities, { conversationId: GROUP });
    await screen.findByText('群里好');
    const editor = screen.getByRole('textbox', { name: '发消息' });
    const toggle = screen.getByRole('button', { name: '发小结' });
    fireEvent.change(editor, { target: { value: '普通消息' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await screen.findByRole('button', { name: '发送中' });
    fireEvent.click(toggle);
    fireEvent.change(screen.getByRole('textbox', { name: '小结标签' }), { target: { value: 'new' } });
    fireEvent.change(editor, { target: { value: '之后写的草稿' } });
    await act(async () => accept({
      status: 'accepted', operationKey: 'k', conversationId: GROUP, messageId: 'g-delayed',
      duplicate: false, notice: '已发送',
    }));
    expect(calls.posts).toHaveLength(1);
    expect(calls.posts[0]?.tags).toBeUndefined();
    expect(calls.posts[0]?.kind).not.toBe('recap');
    expect(editor).toHaveValue('之后写的草稿');
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('textbox', { name: '小结标签' })).toHaveValue('new');
  });

  it('lets a human create a typed recap with optional tags from the normal group composer and resets mode', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: GROUP });
    await screen.findByText('群里好');
    const toggle = screen.getByRole('button', { name: '发小结' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    const tagsInput = screen.getByRole('textbox', { name: '小结标签' });
    fireEvent.change(tagsInput, { target: { value: 'release, v1' } });
    const input = screen.getByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: '人写的群小结' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.posts).toEqual([
      expect.objectContaining({
        conversationId: GROUP,
        message: '人写的群小结',
        kind: 'recap',
        tags: ['release', 'v1'],
      }),
    ]));
    expect(await screen.findByRole('article', { name: 'Recap' })).toHaveTextContent('人写的群小结');
    expect(screen.getByRole('button', { name: '发小结' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('textbox', { name: '小结标签' })).toBeNull();
  });

  it('lets a human create a typed recap from the normal direct-chat composer via message.send', async () => {
    const { capabilities, calls } = world();
    open(capabilities, { conversationId: DOCUMENT });
    await screen.findByRole('button', { name: 'mobe://share/abc' });
    fireEvent.click(screen.getByRole('button', { name: '发小结' }));
    fireEvent.change(screen.getByRole('textbox', { name: '小结标签' }), { target: { value: 'design' } });
    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '人写的单聊小结' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(calls.sent).toEqual([
      expect.objectContaining({
        message: '人写的单聊小结',
        kind: 'recap',
        tags: ['design'],
      }),
    ]));
    expect(await screen.findByRole('article', { name: 'Recap' })).toHaveTextContent('人写的单聊小结');
    expect(screen.getByRole('button', { name: '发小结' })).toHaveAttribute('aria-pressed', 'false');
  });
});

describe('a group member that stands at its own question', () => {
  it('names the member and gives its command, and leaves out Agents that are not in the group', async () => {
    const { capabilities, calls } = world();
    const agent = (agentId: string, actor: string, displayName: string) => ({
      actor, agentId, uri: `agent:owner:node:${actor}`, displayName, owner: 'owner', host: 'node', provider: null, model: null,
      harness: 'claude', preferredHarness: 'claude', capabilities: [], cwd: null, homeMtimeMs: null, createdAtMs: null,
      hasLastSessionId: null, lastActiveAtMs: null, runState: { runtime: 'online', summaryState: 'abnormal', waiting: 'trust' },
    });
    const cellGet = async () => ({ ok: true, snapshot: null, cell: { cellId: 'c.1', revision: 1,
      members: [{ ref: WORKER, role: 'harness' }], params: {} } });
    open({ ...capabilities, agents: {
      list: async () => [agent(WORKER_ID, 'worker', 'Worker'), agent('a.outside', 'outside', 'Outside')], cellGet,
    } as never }, { conversationId: GROUP });
    await waitFor(() => expect(screen.queryAllByRole('status').map(node => node.textContent)).toContain(
      'Worker：等你在终端里确认是否信任这个文件夹。请在运行它的电脑上执行 mobe agent tui attach worker'));
    expect(screen.queryByText(/Outside：/)).toBeNull();
    expect(calls.getGroup).toEqual([GROUP]);
  });
});

describe('当前对话的消息操作', () => {
  function deferredWrite() {
    let resolve!: () => void;
    let reject!: (error: Error) => void;
    const promise = new Promise<void>((done, fail) => { resolve = done; reject = fail; });
    return { promise, resolve, reject };
  }
  const text = '  原文  🙂\nhttps://example.test/a?b=c  ';
  const view = (scope = 'one', body = text, removed = false, onRecheck?: ChatActions['onRecheck']) => <ChatView model={chatViewModel({
    subject: SUBJECT, now: NOW, composer: 'ready', draft: '草稿',
    membership: removed ? 'removed' : null,
    history: { status: 'ready', messages: [
      { id: 'first', author: 'user', text: '上一条原文', targetId: WORKER },
      { id: 'second', author: 'assistant', text: body, targetId: WORKER, createdAt: new Date(NOW).toISOString(),
        replyTo: { messageId: 'first', authorName: '我', excerpt: '别复制引用' } },
      { id: 'missing', author: 'assistant', text: '不可读', bodyNotRecorded: true, targetId: WORKER },
    ] },
  })} actions={{ ...NOOP, messageScope: scope, onRecheck }} />;
  const click = (label: string) => fireEvent.click(screen.getByRole('button', { name: label }));
  const inspect = () => {
    fireEvent.click(screen.getAllByRole('button', { name: '消息操作' })[1]!);
    fireEvent.click(screen.getByRole('menuitem', { name: '消息详情' }));
  };
  afterEach(() => vi.unstubAllGlobals());

  it('F12.09 只复制所选正文，完成写入才确认', async () => {
    const pending = deferredWrite();
    const writeText = vi.fn(() => pending.promise);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    render(view());
    inspect();
    click('复制正文');
    expect(writeText).toHaveBeenCalledWith(text);
    expect(screen.queryByText('已复制')).toBeNull();
    expect(screen.queryByLabelText('手动复制正文')).toBeNull();
    await act(async () => pending.resolve());
    expect(screen.getByText('已复制')).toBeInTheDocument();
    expect(screen.getByDisplayValue('草稿')).toBeInTheDocument();
  });

  it('F12.09 无写入能力时选中原文，失权关闭，未记录正文没有操作', async () => {
    vi.stubGlobal('navigator', {});
    const { rerender } = render(view());
    expect(screen.getAllByRole('button', { name: '消息操作' })).toHaveLength(2);
    inspect();
    click('复制正文');
    const field = await screen.findByLabelText<HTMLTextAreaElement>('手动复制正文');
    expect(field.readOnly).toBe(true);
    expect(field.value.slice(field.selectionStart, field.selectionEnd)).toBe(text);
    rerender(view('one', text, true));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByRole('button', { name: '消息操作' })).toBeNull();
  });

  it.each([true, false])('F12.09 离开再返回后忽略迟到的写入结果 %s', async ok => {
    const pending = deferredWrite();
    vi.stubGlobal('navigator', { clipboard: { writeText: () => pending.promise } });
    const { rerender } = render(view());
    inspect();
    click('复制正文');
    rerender(view('two'));
    rerender(view());
    const draft = screen.getByDisplayValue('草稿');
    draft.focus();
    await act(async () => { if (ok) pending.resolve(); else pending.reject(new Error()); });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('已复制')).toBeNull();
    expect(draft).toHaveFocus();
  });

  it('F13.02 在已读到的正文中按编号定位，过滤未记录内容，换会话清空', async () => {
    const { container, rerender } = render(view());
    click('搜索本对话');
    const field = screen.getByLabelText('查找消息');
    fireEvent.change(field, { target: { value: '不可读' } });
    expect(screen.getByText('已加载消息中无匹配')).toBeInTheDocument();
    fireEvent.change(field, { target: { value: '原文' } });
    const hit = () => container.querySelector('.chat-message--highlight')?.getAttribute('data-message-id');
    await waitFor(() => expect(hit()).toBe('second'));
    click('上一条匹配');
    await waitFor(() => expect(hit()).toBe('first'));
    click('下一条匹配');
    await waitFor(() => expect(hit()).toBe('second'));
    rerender(view('two'));
    expect(screen.queryByLabelText('查找消息')).toBeNull();
  });

  it('F28.03 只核实选中的消息，失败不保留上次成功，也不会发送', async () => {
    const read = vi.fn().mockResolvedValueOnce('已写入原对话').mockRejectedValueOnce(new Error('offline'));
    render(view('one', text, false, read));
    inspect();
    click('重新核实');
    await screen.findByText('已写入原对话');
    expect(read).toHaveBeenCalledWith('second', text, false, expect.any(AbortSignal));
    click('重新核实');
    await screen.findByText('暂时无法核实，请稍后重试。');
    expect(screen.queryByText('已写入原对话')).toBeNull();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('F28.03 失权后忽略迟到的核实结果', async () => {
    const pending = deferredWrite();
    const read = vi.fn(async () => { await pending.promise; return '已写入原对话'; });
    const { rerender } = render(view('one', text, false, read));
    inspect();
    click('重新核实');
    expect(screen.getByRole('button', { name: '正在核实…' })).toBeDisabled();
    rerender(view('one', text, true, read));
    await act(async () => pending.resolve());
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByText('已写入原对话')).toBeNull();
  });

  it('F28.05 单条详情显示作者、完整时间与所属对话，撤回时关闭', () => {
    const { rerender } = render(view());
    inspect();
    const panel = screen.getByRole('dialog', { name: '消息详情' });
    expect(panel).toHaveTextContent('发送者Worker');
    expect(panel).toHaveTextContent('所在对话Worker');
    expect(panel.querySelector('time')).toHaveAttribute('datetime', new Date(NOW).toISOString());
    rerender(view('one', ''));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

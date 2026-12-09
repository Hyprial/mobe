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
 * - jsdom evidence only; it proves neither the Contract Mock world, a real daemon nor a browser.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import {
  ChatView,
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

function Harness({ capabilities, route, navigate, openPanel }: {
  readonly capabilities: GuiCapabilities;
  readonly route: { readonly conversationId?: string; readonly targetUri?: string; readonly focusMessageId?: string };
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
}) {
  const chat = useChatController({ capabilities, route, navigate, openPanel });
  return <ChatView {...chat} />;
}

function open(capabilities: GuiCapabilities, route: { conversationId?: string; targetUri?: string; focusMessageId?: string }) {
  const navigate = vi.fn();
  const openPanel = vi.fn();
  const view = render(<Harness capabilities={capabilities} route={route} navigate={navigate} openPanel={openPanel} />);
  return { ...view, navigate, openPanel };
}

const NOOP: ChatActions = { onDraftChange: () => {}, onOpenReference: () => {} };
const SUBJECT: ChatSubjectModel = { kind: 'direct', id: DOCUMENT, title: 'Worker',
  avatar: { kind: 'agent', name: 'Worker' }, panel: { kind: 'agent', agentId: WORKER_ID } };

describe('ChatView renders its model', () => {
  function show(model: ReturnType<typeof chatViewModel>, actions: ChatActions = NOOP) {
    return render(<ChatView model={model} actions={actions} />);
  }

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
});

describe('useChatController', () => {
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
    expect(within(page).getByText('还没有消息')).toBeInTheDocument();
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
});

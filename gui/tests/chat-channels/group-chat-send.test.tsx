/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Covers `useChatController` + `ChatView` + `GroupSendController`:
 *   1. All four send states (`in-flight`, `accepted`, `definitive-failure`, `unknown`) with draft preservation,
 *      revision-to-resend after refusal, no retry button on `unknown`, and dismiss-unknown button.
 *   2. Immediate display of accepted optimistic row and id-based deduplication on the next polled history refresh.
 *   3. Quote button on ordinary messages only (never on membership events), quote chip above composer, cancel quote,
 *      and `replyTo` sent in `conversations.post`.
 *   4. One click = one request (repeat clicks/Enter blocked while in-flight), plus controller unit checks for zero
 *      extra calls on non-send actions.
 *   5. A group send in `unknown` never blocks 1:1 `message.send`.
 *   6. Refusal-before-dispatch notifications and hiding the composer on `CONVERSATION_NOT_MEMBER`.
 * - The send button carries `disabled` while a post is in flight and while its unknown result is not dismissed.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useReducer, useState, type ReactNode } from 'react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { HttpError, MethodRefusedError, type MethodAccess } from '../../src/client';
import { createGeneratedClient } from '../../src/client/generated';
import { NotificationsProvider } from '../../src/components/notifications';
import { ToastHost } from '../../src/components/ToastHost';
import { createFixtureState } from '../../src/dev/fixtures/fixture-state';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import {
  GROUP_POST_UNKNOWN_NOTICE,
  GroupSendController,
  TabDrafts,
  createChatSendApi,
  createGroupPostApiFromClient,
  type ChatSendStorage,
  type GroupChatReadApi,
  type GroupPostApi,
  type HistoryPage,
  type MessageReadApi,
} from '../../src/features/chat-channels';
import { appReducer } from '../../src/state/appReducer';
import type { GuiRoute } from '../../src/state/routes';
import { DEMO_BASELINE } from '../support/demo-baseline';
import { expectUnavailableToast } from '../support/notify-harness';

const OWNER = 'user:alice';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const WORKER_URI = 'agent:alice:node:worker';

const groupHead = {
  conversationId: GROUP_ID,
  title: 'release',
  memberCount: 2,
  lastMessageAtMs: 5000,
};

const baseEntries: HistoryPage['entries'] = [
  {
    kind: 'message',
    messageId: 'm-sys-1',
    conversationId: GROUP_ID,
    from: OWNER,
    to: GROUP_ID,
    intent: 'request',
    createdAtMs: 1000,
    message: 'alice created the group "release"',
    origin: {},
    messageClass: 'system',
    system: { event: 'created', memberId: OWNER },
  },
  {
    kind: 'message',
    messageId: 'm-worker-1',
    conversationId: GROUP_ID,
    from: WORKER_ID,
    to: GROUP_ID,
    intent: 'request',
    createdAtMs: 2000,
    message: 'ready to tag release',
    origin: {},
    messageClass: 'interaction',
  },
];

function memoryStorage(): ChatSendStorage {
  const values = new Map<string, string>();
  return {
    getItem: (name) => values.get(name) ?? null,
    setItem(name, value) { values.set(name, value); },
    removeItem(name) { values.delete(name); },
  };
}

function NotifyShell({ children }: { readonly children: ReactNode }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => createFixtureState(DEMO_BASELINE));
  return (
    <NotificationsProvider dispatch={dispatch}>
      {children}
      <ToastHost notices={state.notices} dispatch={dispatch} />
    </NotificationsProvider>
  );
}

function ChatShell({
  capabilities,
  initialConversationId = GROUP_ID,
  withRecents = false,
  draftOrg,
}: {
  readonly capabilities: GuiCapabilities;
  readonly initialConversationId?: string | null;
  readonly withRecents?: boolean;
  readonly draftOrg?: string;
}) {
  const [conversationId, setConversationId] = useState<string | null>(initialConversationId);
  const navigate = (route: GuiRoute) => {
    if (route.page === 'chat') setConversationId(route.conversationId ?? null);
  };
  const chat = useChatController({
    capabilities,
    route: conversationId ? { conversationId } : {},
    draftOrg,
    navigate,
  });
  return (
    <>
      {withRecents && (
        <ConnectedRecents
          capabilities={capabilities}
          ports={{ avatar: {} }}
          selectedId={conversationId}
          onOpen={(id) => setConversationId(id)}
        />
      )}
      <ChatView {...chat} />
    </>
  );
}

function makeCapabilities(options: {
  postInvoke?: (params: Record<string, unknown>) => Promise<unknown>;
  groupHistory?: GroupChatReadApi['history'];
  directSend?: (params: unknown) => Promise<unknown>;
  access?: MethodAccess;
  groupPost?: GroupPostApi;
} = {}) {
  const postCalls: Array<Record<string, unknown>> = [];
  const directCalls: unknown[] = [];
  const client = createGeneratedClient({
    invoke: async <T,>(method: string, params: unknown = {}): Promise<T> => {
      const record = params as Record<string, unknown>;
      if (method === 'conversations.post') {
        postCalls.push(record);
        if (options.postInvoke) return options.postInvoke(record) as Promise<T>;
        return {
          ok: true,
          actingPrincipal: OWNER,
          operationId: record.idempotencyKey,
          conversationId: GROUP_ID,
          messageId: 'm-sent-1',
          deliveries: [{ accepted: true, conversationId: GROUP_ID, messageId: 'm-sent-1', queued: false, target: GROUP_ID }],
        } as T;
      }
      throw new Error(`unexpected method: ${method}`);
    },
  });

  const messageRead: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [{ documentId: 'c.1', conversationId: 'conv-1', peer: WORKER_URI, lastMessageAtMs: 100 }],
      groups: [groupHead],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };

  const chatSend = createChatSendApi({
    send: async (params) => {
      directCalls.push(params);
      if (options.directSend) return options.directSend(params);
      return {
        ok: true,
        actingPrincipal: OWNER,
        operationId: params.idempotencyKey,
        conversationId: 'conv-1',
        messageId: 'd-sent-1',
        deliveries: [{ target: WORKER_URI, messageId: 'd-sent-1', accepted: true, queued: false }],
      };
    },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage: memoryStorage(), randomBytes: () => new Uint8Array(32).fill(5) });

  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    chatTargets: async () => [{
      targetKind: 'agent',
      targetUri: WORKER_URI,
      actor: WORKER_URI,
      deliverable: true,
      agentId: WORKER_ID,
      displayName: 'worker',
      status: 'online',
    }],
    messageRead,
    groupChatRead: {
      history: options.groupHistory ?? (async () => ({ entries: baseEntries, nextCursor: null })),
    },
    groupPost: options.groupPost ?? createGroupPostApiFromClient(client, {
      access: options.access,
      randomBytes: () => new Uint8Array(32).fill(3),
    }),
    chatSend,
    chatSession: { actor: OWNER, generation: 'g-1' },
  };

  return { capabilities, postCalls, directCalls };
}

it.each([['group', 'team'], ['direct', 'team'], ['group', 'other'], ['direct', 'other']])(
  'reopens a phone %s composer only in a verified org (%s) and sends on a click', async (kind, org) => {
    let cache: string | null = null;
    const memory = {
      getItem: () => cache,
      setItem: (_: string, value: string) => { cache = value; },
      removeItem: () => { cache = null; },
    };
    const history = [...baseEntries];
    const conversationId = kind === 'group' ? GROUP_ID : 'c.1';
    const message = '手动发送前保持原文';
    const open = (generation: string) => {
      const store = new TabDrafts(memory, 'phone', generation !== 'one', true);
      const fixture = makeCapabilities({
        groupHistory: async () => ({ entries: [...history], nextCursor: null }),
      });
      const capabilities: GuiCapabilities = {
        ...fixture.capabilities,
        chatSession: { actor: OWNER, generation },
        chatDrafts: { owner: OWNER, store },
      };
      store.groupAccess(GROUP_ID, 'first join', true);
      const view = render(<ChatShell capabilities={capabilities} initialConversationId={conversationId} draftOrg={generation === 'one' ? 'team' : org} />);
      return { store, ...fixture, ...view };
    };
    const before = open('one');
    const input = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: message } });
    expect(cache).toContain(message);
    before.store.retire(false);
    before.unmount();
    const missing = ['first', 'second', 'third'];
    history.push(...missing.map((messageId, index) => ({
      ...baseEntries[1], messageId, createdAtMs: 3000 + index, message: messageId,
    })));
    const after = open('two');
    const restored = await screen.findByRole('textbox', { name: '发消息' });
    if (org !== 'team') {
      expect(restored).toHaveValue('');
      expect(cache).toBeNull();
      return;
    }
    await waitFor(() => expect(restored).toHaveValue(message));
    if (kind === 'group') {
      const ids = [...after.container.querySelectorAll('[data-message-id]')].map(row => row.getAttribute('data-message-id'));
      expect(ids.filter(id => id && missing.includes(id))).toEqual(missing);
    }
    expect([...before.postCalls, ...before.directCalls, ...after.postCalls, ...after.directCalls]).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(restored).toHaveValue(''));
    expect([...after.postCalls, ...after.directCalls]).toEqual([expect.objectContaining({ message })]);
    expect(cache).toBeNull();
  },
);

it.each(['group', 'direct', 'rejoined', 'other org'])('checks the original identity before retaining new text typed during %s verification', async kind => {
  let cache: string | null = null;
  const memory = {
    getItem: () => cache,
    setItem: (_: string, value: string) => { cache = value; },
    removeItem: () => { cache = null; },
  };
  const group = kind === 'group' || kind === 'rejoined';
  const open = (generation: string, pending: boolean) => {
    const store = new TabDrafts(memory, 'phone', true, true);
    const fixture = makeCapabilities();
    const capabilities = {
      ...fixture.capabilities,
      chatSession: { actor: OWNER, generation },
      chatDrafts: { owner: OWNER, store },
    };
    const chat = (draftOrg?: string) => <ChatShell capabilities={capabilities}
      initialConversationId={group ? GROUP_ID : 'c.1'} draftOrg={draftOrg} />;
    if (group && !pending) store.groupAccess(GROUP_ID, 'first join', true);
    const view = render(chat(group || !pending ? 'team' : undefined));
    return {
      ...fixture, ...view, store,
      verify: () => {
        if (group) store.groupAccess(GROUP_ID, kind === 'rejoined' ? 'second join' : 'first join', true);
        else view.rerender(chat(kind === 'other org' ? 'other' : 'team'));
      },
    };
  };
  const first = open('first', false);
  const original = await screen.findByRole('textbox', { name: '发消息' });
  fireEvent.change(original, { target: { value: '旧输入' } });
  expect(cache).toContain('旧输入');
  first.store.retire(false);
  first.unmount();
  const second = open('second', true);
  const input = await screen.findByRole('textbox', { name: '发消息' });
  expect(input).toHaveValue('');
  fireEvent.change(input, { target: { value: '核对中本人新增' } });
  expect(cache ?? '').not.toContain('核对中本人新增');
  fireEvent.keyDown(input, { key: 'Enter' });
  expect([...second.postCalls, ...second.directCalls]).toEqual([]);
  await act(async () => second.verify());
  if (kind === 'rejoined' || kind === 'other org') {
    expect(cache).toBeNull();
    expect(input).toHaveValue('');
    return;
  }
  await waitFor(() => expect(cache).toContain('核对中本人新增'));
  expect(input).toHaveValue('核对中本人新增');
  second.store.retire(false);
  second.unmount();
  const last = open('third', false);
  const restored = await screen.findByRole('textbox', { name: '发消息' });
  await waitFor(() => expect(restored).toHaveValue('核对中本人新增'));
  expect([...last.postCalls, ...last.directCalls]).toEqual([]);
});

describe('GroupSendController request budget', () => {
  it('issues 1 port call for send and 0 for draft, reply target, clear, and dismiss', async () => {
    const postSpy = vi.fn(async () => ({
      status: 'unknown' as const,
      operationKey: 'k'.repeat(43),
      reason: 'dispatch-unknown' as const,
      notice: GROUP_POST_UNKNOWN_NOTICE,
    }));
    const controller = new GroupSendController({ post: { post: postSpy }, identity: OWNER });

    controller.setDraft(GROUP_ID, 'hello');
    controller.setReplyTarget(GROUP_ID, {
      id: 'm-1',
      targetId: GROUP_ID,
      author: 'assistant',
      authorName: 'worker',
      text: 'ready',
    });
    controller.clearReplyTarget(GROUP_ID);
    expect(postSpy).toHaveBeenCalledTimes(0);

    await controller.send(GROUP_ID, 'hello');
    expect(postSpy).toHaveBeenCalledTimes(1);

    await controller.send(GROUP_ID, 'blocked while unknown');
    expect(postSpy).toHaveBeenCalledTimes(1);

    controller.dismissUnknown(GROUP_ID);
    expect(postSpy).toHaveBeenCalledTimes(1);
    expect(controller.getSnapshot().drafts[GROUP_ID]).toBe('hello');
  });
});

describe('ChatView group send and reply', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows a sending bubble and replaces it by receipt ID even if history arrives first', async () => {
    let resolvePost!: (value: unknown) => void;
    let historyPhase = 0;
    const historySpy = vi.fn(async (_id: string, _cursor?: string, mode?: string) => {
      historyPhase += 1;
      const sentEntry: HistoryPage['entries'][number] = {
        kind: 'message',
        messageId: 'm-sent-1',
        conversationId: GROUP_ID,
        from: OWNER,
        to: GROUP_ID,
        intent: 'request',
        createdAtMs: 6000,
        message: 'ship v1.0',
        origin: {},
        messageClass: 'interaction',
      };
      if (historyPhase === 3 && mode === 'after') {
        throw Object.assign(new Error('cursor expired'), { code: 'INVALID_ARGUMENT' });
      }
      if (historyPhase > 2) {
        return { entries: mode === 'after' ? [] : baseEntries, nextCursor: null, headCursor: 'h-3' };
      }
      if (historyPhase === 2) {
        return { entries: [sentEntry], nextCursor: null, headCursor: 'h-2' };
      }
      return { entries: baseEntries, nextCursor: null, headCursor: 'h-1' };
    });

    const { capabilities, postCalls } = makeCapabilities({
      groupHistory: historySpy,
      postInvoke: () => new Promise((resolve) => { resolvePost = resolve; }),
    });

    let notify!: (kind: 'history' | 'reset' | 'interrupted') => void;
    render(<ChatShell capabilities={{ ...capabilities, watchHistory: (_id, callback) => {
      notify = callback;
      return vi.fn();
    } }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    await within(list).findByText('ready to tag release');

    const input = screen.getByRole('textbox', { name: '发消息' });
    expect(input).toHaveAttribute('placeholder', '给 release 发消息，@ 提及成员');
    fireEvent.change(input, { target: { value: 'ship v1.0' } });

    const sendButton = screen.getByRole('button', { name: '发送' });
    fireEvent.click(sendButton);
    fireEvent.click(screen.getByRole('button', { name: '发送中' }));
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(postCalls).toHaveLength(1);
    expect(within(list).getByText('发送中…')).toHaveAttribute('role', 'status');
    expect(within(list).getByText('ship v1.0')).toBeVisible();
    expect(within(list).queryByRole('button', { name: '回复：ship v1.0' })).toBeNull();
    expect(historySpy).toHaveBeenCalledTimes(1);

    await act(async () => { notify('history'); });
    expect(list.querySelector('[data-message-id="m-sent-1"]')).toBeInTheDocument();
    expect(within(list).getByText('发送中…')).toBeVisible();
    await act(async () => {
      resolvePost({
        ok: true,
        actingPrincipal: OWNER,
        operationId: postCalls[0].idempotencyKey,
        conversationId: GROUP_ID,
        messageId: 'm-sent-1',
        deliveries: [{ accepted: true, conversationId: GROUP_ID, messageId: 'm-sent-1', queued: false, target: GROUP_ID }],
      });
    });

    expect(input).toHaveValue('');
    expect(historySpy).toHaveBeenCalledTimes(2);
    expect(within(list).getAllByText('ship v1.0')).toHaveLength(1);
    expect(within(list).queryByText('发送中…')).toBeNull();

    await act(async () => { notify('interrupted'); });
    expect(screen.getByText('实时消息更新已中断。')).toBeVisible();
    expect(screen.getByText('ready to tag release')).toBeVisible();
    expect(screen.queryByText('ship v1.0')).toBeNull();
    await act(async () => { notify('reset'); });
    expect(screen.queryByText('实时消息更新已中断。')).toBeNull();
    expect(postCalls).toHaveLength(1);
  });

  it('supports replying only to ordinary messages and sends replyTo in conversations.post', async () => {
    const { capabilities, postCalls } = makeCapabilities();
    render(<ChatShell capabilities={capabilities} />);

    const list = await screen.findByRole('list', { name: '消息' });
    await within(list).findByText('ready to tag release');

    const sysRow = list.querySelector<HTMLLIElement>('[data-message-id="m-sys-1"]')!;
    expect(within(sysRow).queryByRole('button', { name: /^回复/ })).not.toBeInTheDocument();

    const workerRow = list.querySelector<HTMLLIElement>('[data-message-id="m-worker-1"]')!;
    const replyButton = within(workerRow).getByRole('button', { name: '回复：ready to tag release' });
    fireEvent.click(replyButton);
    expect(postCalls).toHaveLength(0);

    const quoteChip = screen.getByRole('group', { name: '回复 worker' });
    expect(within(quoteChip).getByText('ready to tag release')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: '取消引用' }));
    expect(screen.queryByRole('group', { name: '回复 worker' })).not.toBeInTheDocument();

    fireEvent.click(replyButton);
    expect(screen.getByRole('group', { name: '回复 worker' })).toBeVisible();

    fireEvent.change(screen.getByRole('textbox', { name: '发消息' }), { target: { value: '@worker go ahead' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await waitFor(() => expect(postCalls).toHaveLength(1));
    expect(postCalls[0].replyTo).toBe('m-worker-1');
    expect(screen.queryByRole('group', { name: '回复 worker' })).not.toBeInTheDocument();
    const sentRow = list.querySelector<HTMLLIElement>('[data-message-id="m-sent-1"]')!;
    const quoteRef = within(sentRow).getByRole('button', { name: '查看原消息：worker' });
    expect(within(quoteRef).getByText('ready to tag release')).toBeVisible();
  });

  it('preserves draft on refusal and allows revising to resend', async () => {
    let fail = true;
    const { capabilities, postCalls } = makeCapabilities({
      postInvoke: async (params) => {
        if (fail) {
          throw new HttpError('INVALID_ARGUMENT', 'bad summary', 400, {
            method: 'conversations.post',
            requestId: 'r-bad',
            status: 400,
            dispatch: 'dispatched',
            catalogDigest: 'd',
            attempts: 1,
            startedAt: 1,
            durationMs: 1,
          });
        }
        return {
          ok: true,
          actingPrincipal: OWNER,
          operationId: params.idempotencyKey,
          conversationId: GROUP_ID,
          messageId: 'm-retry-ok',
          deliveries: [{ accepted: true, conversationId: GROUP_ID, messageId: 'm-retry-ok', queued: false, target: GROUP_ID }],
        };
      },
    });

    render(<ChatShell capabilities={capabilities} />);
    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'initial draft' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('发送失败：发送参数无效，本次未发送。');
    expect(input).toHaveValue('initial draft');

    fail = false;
    fireEvent.change(input, { target: { value: 'revised draft' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expect(postCalls).toHaveLength(2));
    expect(input).toHaveValue('');
  });

  it('F29.01 #3425 rechecks an uncertain recap twice without sending a second post or dropping the draft', async () => {
    const history = vi.fn<GroupChatReadApi['history']>().mockResolvedValue({ entries: baseEntries, nextCursor: null, headCursor: 'h-1' });
    const { capabilities, postCalls } = makeCapabilities({
      groupHistory: history,
      postInvoke: async () => { throw new Error('lost receipt'); },
    });
    render(<ChatShell capabilities={capabilities} />);
    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.click(screen.getByRole('button', { name: '发小结' }));
    fireEvent.change(input, { target: { value: '群聊小结' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await screen.findByText(GROUP_POST_UNKNOWN_NOTICE);
    await waitFor(() => expect(history).toHaveBeenCalledWith(GROUP_ID, 'h-1', 'after'));
    for (let i = 0; i < 2; i++) {
      const reads = history.mock.calls.length;
      fireEvent.click(screen.getByRole('button', { name: '重新核实' }));
      await waitFor(() => expect(history.mock.calls.length).toBeGreaterThan(reads));
      expect(input).toHaveValue('群聊小结');
      expect(screen.getByText('待核对')).toBeVisible();
      expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
    }
    expect(postCalls).toHaveLength(1);
    expect(postCalls[0]).toMatchObject({ kind: 'recap', conversationId: GROUP_ID });
  });

  it('shows unknown notice without retry button, preserves draft, allows dismissing, and keeps 1:1 send working', async () => {
    const history = vi.fn<GroupChatReadApi['history']>()
      .mockResolvedValueOnce({ entries: baseEntries, nextCursor: null, headCursor: 'h-1' })
      .mockResolvedValue({ entries: [], nextCursor: null, headCursor: 'h-1' });
    const { capabilities, postCalls, directCalls } = makeCapabilities({
      groupHistory: history,
      postInvoke: async () => { throw new Error('socket closed'); },
    });

    const route = render(<ChatShell capabilities={capabilities} withRecents />);
    const groupInput = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(groupInput, { target: { value: 'ambiguous group msg' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(await screen.findByText(GROUP_POST_UNKNOWN_NOTICE)).toBeVisible();
    expect(screen.getByText('待核对')).toBeVisible();
    expect(document.querySelector('li[data-message-id^="local:send:"] .chat-message__bubble')).toBeNull();
    await waitFor(() => expect(history).toHaveBeenCalledWith(GROUP_ID, 'h-1', 'after'));
    expect(postCalls).toHaveLength(1);
    expect(groupInput).toHaveValue('ambiguous group msg');
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(postCalls).toHaveLength(1);

    route.unmount();
    render(<ChatShell capabilities={capabilities} withRecents />);
    expect(await screen.findByText(GROUP_POST_UNKNOWN_NOTICE)).toBeVisible();
    expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
    const nav = screen.getByRole('navigation', { name: '最近对话' });
    fireEvent.click(within(nav).getByRole('button', { name: /worker/ }));
    const directInput = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(directInput).toHaveAttribute('placeholder', '给 worker 发消息'));
    fireEvent.change(directInput, { target: { value: 'direct ping' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await waitFor(() => expect(directCalls).toHaveLength(1));
    expect(await screen.findByText('direct ping')).toBeVisible();

    fireEvent.click(within(nav).getByRole('button', { name: /release/ }));
    expect(await screen.findByText(GROUP_POST_UNKNOWN_NOTICE)).toBeVisible();
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('ambiguous group msg');

    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    expect(screen.queryByText(GROUP_POST_UNKNOWN_NOTICE)).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('ambiguous group msg');
    expect(postCalls).toHaveLength(1);
  });

  it('hides composer on CONVERSATION_NOT_MEMBER history and notifies when conversations.post is refused', async () => {
    const refused = makeCapabilities({
      access: (method) => (method === 'conversations.post'
        ? { available: false, code: 'METHOD_NOT_FOUND' }
        : { available: true }),
    });

    const view = render(
      <NotifyShell>
        <ChatShell capabilities={refused.capabilities} />
      </NotifyShell>,
    );

    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'try refused post' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await waitFor(() => expectUnavailableToast('发送消息暂不可用。'));
    expect(refused.postCalls).toHaveLength(0);
    expect(input).toHaveValue('try refused post');
    view.unmount();

    const notMember = makeCapabilities({
      groupHistory: async () => {
        throw new HttpError('CONVERSATION_NOT_MEMBER', 'removed', 403, {
          method: 'conversations.history',
          requestId: 'r-nm',
          status: 403,
          dispatch: 'dispatched',
          catalogDigest: 'd',
          attempts: 1,
          startedAt: 1,
          durationMs: 1,
        });
      },
    });
    render(<ChatShell capabilities={notMember.capabilities} />);
    expect(await screen.findByText('暂时无法访问群聊。')).toBeVisible();
    expect(screen.getByText('请检查网络连接和群成员资格后重试。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
  });

  it('throws MethodRefusedError check safely when post port itself rejects before dispatch', async () => {
    const { capabilities } = makeCapabilities({
      postInvoke: async () => { throw new MethodRefusedError('conversations.post', 'METHOD_NOT_CALLABLE'); },
    });
    render(
      <NotifyShell>
        <ChatShell capabilities={capabilities} />
      </NotifyShell>,
    );
    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'hello' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => expectUnavailableToast('发送消息暂不可用。'));
    expect(input).toHaveValue('hello');
  });

  it('disables the send button while a group post is in flight and after an unknown result until it is dismissed', async () => {
    let failPost!: (reason: unknown) => void;
    const { capabilities, postCalls } = makeCapabilities({
      postInvoke: () => new Promise((_resolve, reject) => { failPost = reject; }),
    });
    render(<ChatShell capabilities={capabilities} />);
    const input = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(input, { target: { value: 'ambiguous group msg' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    expect(screen.getByRole('button', { name: '发送中' })).toBeDisabled();
    await act(async () => { failPost(new Error('socket closed')); });
    expect(await screen.findByText(GROUP_POST_UNKNOWN_NOTICE)).toBeVisible();
    expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: '关闭提示' }));
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    expect(postCalls).toHaveLength(1);
  });
});

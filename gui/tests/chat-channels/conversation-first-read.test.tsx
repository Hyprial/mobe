/**
 * Decision record (P1 layer G, 2026-12-09):
 * - First-read history completeness (`pageCompleteness`, `recordAvailable`, `bodyOmitted`) across `message-read-api`,
 *   `ConnectedChatController`, `GroupChatController`, and the one `ChatView` driven by `useChatController` (direct,
 *   group, and read-only without a composer).
 * - The shared empty-page matrix checks that the history notice is visible before the first row arrives.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { HttpError } from '../../src/client';
import { createGeneratedClient } from '../../src/client/generated';
import { ChatView, useChatController } from '../../src/features/chat';
import {
  ConnectedChatController,
  GroupChatController,
  createGroupChatReadApiFromClient,
  createMessageReadApi,
  createMessageReadApiFromClient,
  type GroupChatReadApi,
  type HistoryPage,
  type MessageReadApi,
} from '../../src/features/chat-channels';
import type { ChatRoute } from '../../src/state/routes';

const OWNER = 'user:owner';
const TARGET = 'agent:owner:node:worker';
const OTHER_TARGET = 'agent:owner:node:other';
const CONVERSATION = 'conv-default';
const DOCUMENT = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const OTHER_DOCUMENT = 'c.otheraaaaaaaaaaaaaaaaaaaaa';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';

const SYNCING = '历史消息正在同步';
const EMPTY_VIEW = '还没有消息';
const QUEUE_ONLY = '本次读取仅返回本地队列中的消息。';
const UNKNOWN = '历史消息的完整性尚未确认。';
const BODY_NOT_RECORDED = '这条消息没有保存正文。';

type Entry = HistoryPage['entries'][number];
type HistoryCall = [documentId: string, cursor: string | undefined, mode: string | undefined];

function row(id: string, at: number, overrides: Partial<Entry> = {}): Entry {
  return {
    kind: 'message', messageId: id, conversationId: CONVERSATION, from: TARGET, to: OWNER, intent: 'reply',
    createdAtMs: at, message: `text-${id}`, origin: {}, ...overrides,
  };
}

function groupRow(id: string, at: number, overrides: Partial<Entry> = {}): Entry {
  return { ...row(id, at, { conversationId: GROUP_ID, from: OWNER, to: GROUP_ID, intent: 'request' }), ...overrides };
}

function targetRow(uri = TARGET, displayName = 'worker') {
  return { targetKind: 'agent', targetUri: uri, deliverable: true, actor: uri, displayName, status: 'online' };
}

function head(documentId = DOCUMENT, peer = TARGET) {
  return { documentId, conversationId: CONVERSATION, peer, lastMessageAtMs: 2000 };
}

const groupHead = { conversationId: GROUP_ID, title: 'release', memberCount: 2, lastMessageAtMs: 2000 };
const lookup = async () => ({ status: 'unknown' as const, reason: 'not-found' as const });

function httpFailure(code: string, status: number): HttpError {
  return new HttpError(code, code, status, {
    method: 'conversations.history', requestId: 'r-1', status, dispatch: 'dispatched',
    catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
  });
}

function targetIds(controller: ConnectedChatController, targetId = TARGET): string[] {
  return (controller.getSnapshot().entries[targetId]?.messages ?? []).map(message => message.id);
}

function groupIds(controller: GroupChatController, groupId = GROUP_ID): string[] {
  return (controller.getSnapshot().entries[groupId]?.messages ?? []).map(message => message.id);
}

async function opened(entries: readonly Entry[], extra: Partial<HistoryPage> = {}) {
  const controller = new ConnectedChatController({
    targets: async () => [targetRow()], query: async () => [],
    conversations: async () => ({ entries: [head()], nextCursor: null }),
    history: async () => ({ entries: [...entries], nextCursor: null, headCursor: 'h-1', ...extra }),
    identity: OWNER,
  });
  await controller.start();
  controller.select(TARGET);
  await waitFor(() => expect(controller.getSnapshot().entries[TARGET]?.historyStatus).toBe('ready'));
  return controller;
}

function readApi(history: MessageReadApi['history']): MessageReadApi {
  return { query: async () => [], lookup, history, conversations: async () => ({ entries: [head()], nextCursor: null }) };
}

function capabilities(overrides: Partial<GuiCapabilities> = {}): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    chatTargets: async () => [targetRow()],
    chatSession: { actor: OWNER, generation: 'first-read' },
    messageRead: {
      query: async () => [],
      lookup,
      conversations: async () => ({ entries: [head()], groups: [groupHead], nextCursor: null, recordAvailable: true }),
      history: async () => ({ entries: [], nextCursor: null }),
    },
    ...overrides,
  };
}

function Harness({
  capabilities: caps,
  route,
}: {
  readonly capabilities: GuiCapabilities;
  readonly route: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
}) {
  const chat = useChatController({ capabilities: caps, route, navigate: () => {} });
  return <ChatView {...chat} />;
}

describe('message-read-api passes pageCompleteness through without inventing it', () => {
  function clientWith(result: Record<string, unknown>) {
    return createGeneratedClient({ invoke: async <T,>(): Promise<T> => ({
      ok: true, conversationId: DOCUMENT, legacyConversationId: CONVERSATION, threadId: null, entries: [], nextCursor: null, ...result,
    }) as T });
  }

  it.each(['complete', 'syncing', 'unknown'] as const)('passes the legal value %s through', async value => {
    const api = createMessageReadApiFromClient(clientWith({ pageCompleteness: value }));
    expect(await api.history(DOCUMENT, undefined, 'tail')).toEqual({ entries: [], nextCursor: null, pageCompleteness: value });
  });

  it('leaves the field absent when an older response omits it, instead of manufacturing unknown', async () => {
    const api = createMessageReadApiFromClient(clientWith({}));
    const page = await api.history(DOCUMENT);
    expect(page).toEqual({ entries: [], nextCursor: null });
    expect(page).not.toHaveProperty('pageCompleteness');
  });

  it.each(['partial', 1, null, ['complete']].map(value => [value] as const))('rejects the illegal value %j', async value => {
    const api = createMessageReadApiFromClient(clientWith({ pageCompleteness: value }));
    await expect(api.history(DOCUMENT)).rejects.toThrow('历史消息页完整性格式不正确');
  });

  it('treats an explicitly undefined field exactly like an omitted one, which is not an illegal value', async () => {
    const api = createMessageReadApiFromClient(clientWith({ pageCompleteness: undefined }));
    const page = await api.history(DOCUMENT);
    expect(page).toEqual({ entries: [], nextCursor: null });
    expect(page).not.toHaveProperty('pageCompleteness');
  });

  it('passes the field through the group read API and the request port form', async () => {
    const groupClient = createGeneratedClient({ invoke: async <T,>(): Promise<T> => ({
      ok: true, conversationId: GROUP_ID, legacyConversationId: GROUP_ID, threadId: null, entries: [], nextCursor: null, pageCompleteness: 'syncing',
    }) as T });
    expect(await createGroupChatReadApiFromClient(groupClient).history(GROUP_ID, undefined, 'tail'))
      .toEqual({ entries: [], nextCursor: null, pageCompleteness: 'syncing' });
    const port = createMessageReadApi({ request: async () => ({
      ok: true, conversationId: DOCUMENT, entries: [], nextCursor: null, pageCompleteness: 'complete', recordAvailable: true,
    }) });
    expect(await port.history(DOCUMENT)).toEqual({ entries: [], nextCursor: null, pageCompleteness: 'complete', recordAvailable: true });
  });

  it('keeps recordAvailable independent of pageCompleteness on the wire', async () => {
    const api = createMessageReadApiFromClient(clientWith({ recordAvailable: false, pageCompleteness: 'unknown' }));
    expect(await api.history(DOCUMENT)).toMatchObject({ recordAvailable: false, pageCompleteness: 'unknown' });
  });
});

describe('ConnectedChatController records page completeness and re-reads a syncing page', () => {
  it('records pageCompleteness and recordAvailable from the page it answered with', async () => {
    const controller = await opened([row('m1', 1000)], { pageCompleteness: 'syncing', recordAvailable: true });
    expect(controller.getSnapshot().entries[TARGET]).toMatchObject({
      historyStatus: 'ready', pageCompleteness: 'syncing', recordAvailable: true,
    });
  });

  it('keeps unknown, not syncing, when an older response omits pageCompleteness', async () => {
    const controller = await opened([row('m1', 1000)]);
    expect(controller.getSnapshot().entries[TARGET]).toMatchObject({ historyStatus: 'ready', pageCompleteness: 'unknown' });
    expect(controller.getSnapshot().entries[TARGET]?.recordAvailable).toBeUndefined();
  });

  it('resumes incremental reads after the tail completes and retries a syncing incremental range at its original cursor', async () => {
    const history = vi.fn<MessageReadApi['history']>()
      .mockResolvedValueOnce({ entries: [row('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' })
      .mockResolvedValueOnce({ entries: [row('m1', 1000), row('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'complete' })
      .mockResolvedValueOnce({ entries: [row('m4', 4000)], nextCursor: 'h-4', headCursor: 'h-4', pageCompleteness: 'syncing' })
      .mockResolvedValueOnce({ entries: [row('m3', 3000), row('m4', 4000)], nextCursor: null, headCursor: 'h-4', pageCompleteness: 'complete' })
      .mockResolvedValueOnce({ entries: [], nextCursor: null, headCursor: 'h-4', pageCompleteness: 'complete' });
    const controller = new ConnectedChatController({
      targets: async () => [targetRow()], query: async () => [],
      conversations: async () => ({ entries: [head()], nextCursor: null }),
      history, identity: OWNER,
    });
    await controller.start();
    controller.select(TARGET);
    await waitFor(() => expect(targetIds(controller)).toEqual(['m2']));
    await controller.refresh();
    expect(targetIds(controller)).toEqual(['m1', 'm2']);
    await controller.refresh();
    expect(targetIds(controller)).toEqual(['m1', 'm2', 'm4']);
    await controller.refresh();
    await controller.refresh();
    expect(history.mock.calls).toEqual([
      [DOCUMENT, undefined, 'tail'], [DOCUMENT, undefined, 'tail'], [DOCUMENT, 'h-2', 'after'],
      [DOCUMENT, 'h-2', 'after'], [DOCUMENT, 'h-4', 'after'],
    ]);
    expect(targetIds(controller)).toEqual(['m1', 'm2', 'm3', 'm4']);
    expect(controller.getSnapshot().entries[TARGET]?.historyEmpty).toBe(false);
  });

  it('keeps re-reading the same page while syncing even when a re-read fails once', async () => {
    const calls: HistoryCall[] = [];
    const controller = new ConnectedChatController({
      targets: async () => [targetRow()], query: async () => [],
      conversations: async () => ({ entries: [head()], nextCursor: null }),
      history: async (documentId, cursor, mode): Promise<HistoryPage> => {
        calls.push([documentId, cursor, mode]);
        if (calls.length === 2) throw new Error('offline');
        return { entries: [row('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
      },
      identity: OWNER,
    });
    await controller.start();
    controller.select(TARGET);
    await waitFor(() => expect(calls).toHaveLength(1));
    await controller.refresh();
    expect(controller.getSnapshot().entries[TARGET]?.historyError).toBe('消息更新失败：offline');
    expect(targetIds(controller)).toEqual(['m2']);
    await controller.refresh();
    expect(calls.map(call => [call[1], call[2]])).toEqual([[undefined, 'tail'], [undefined, 'tail'], [undefined, 'tail']]);
    expect(controller.getSnapshot().entries[TARGET]).toMatchObject({ historyStatus: 'ready', pageCompleteness: 'syncing', historyError: undefined });
  });
});

describe('GroupChatController records page completeness and re-reads a syncing page', () => {
  function groupController(history: GroupChatReadApi['history']) {
    const controller = new GroupChatController({ read: { history }, identity: OWNER });
    controller.setContext([groupHead], [{ agentId: WORKER_ID, displayName: 'worker' }]);
    return controller;
  }

  it('records pageCompleteness and recordAvailable, keeping unknown for an older response', async () => {
    const syncing = groupController(async () => ({ entries: [groupRow('m1', 1000)], nextCursor: null, pageCompleteness: 'syncing', recordAvailable: true }));
    await syncing.select(GROUP_ID);
    expect(syncing.getSnapshot().entries[GROUP_ID]).toMatchObject({ historyStatus: 'ready', pageCompleteness: 'syncing', recordAvailable: true });
    const older = groupController(async () => ({ entries: [groupRow('m1', 1000)], nextCursor: null }));
    await older.select(GROUP_ID);
    expect(older.getSnapshot().entries[GROUP_ID]).toMatchObject({ historyStatus: 'ready', pageCompleteness: 'unknown' });
    expect(older.getSnapshot().entries[GROUP_ID]?.recordAvailable).toBeUndefined();
  });

  it('keeps the member names and reply authors of an earlier row that arrives on a re-read', async () => {
    let released = false;
    const later = groupRow('m2', 2000, { message: 'later answer', replyTo: { messageId: 'm1', from: WORKER_ID, excerpt: 'earlier question' } });
    const earlier = groupRow('m1', 1000, { from: WORKER_ID, message: 'earlier question' });
    const names = { [WORKER_ID]: 'worker-from-page' };
    const controller = groupController(async (_groupId, cursor, mode): Promise<HistoryPage> => {
      if (mode === 'after') {
        expect(cursor).toBe('h-2');
        return { entries: [], nextCursor: null, headCursor: 'h-2', pageCompleteness: released ? 'complete' : 'syncing', memberNames: names };
      }
      return released
        ? { entries: [earlier, later], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'complete', memberNames: names }
        : { entries: [later], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
    });
    await controller.select(GROUP_ID);
    expect(groupIds(controller)).toEqual(['m2']);
    released = true;
    await controller.refresh();
    const messages = controller.getSnapshot().entries[GROUP_ID].messages;
    expect(messages.map(message => [message.id, message.text, message.author, message.authorName])).toEqual([
      ['m1', 'earlier question', 'assistant', 'worker-from-page'], ['m2', 'later answer', 'user', undefined],
    ]);
    expect(messages[1]?.replyTo).toEqual({ messageId: 'm1', authorName: 'worker-from-page', excerpt: 'earlier question' });
  });

  it('returns to reading after the head cursor once the page is confirmed complete', async () => {
    const calls: HistoryCall[] = [];
    const controller = groupController(async (groupId, cursor, mode): Promise<HistoryPage> => {
      calls.push([groupId, cursor, mode]);
      if (calls.length <= 2) return { entries: [groupRow('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
      if (calls.length === 3) return { entries: [groupRow('m1', 1000), groupRow('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'complete' };
      return { entries: [groupRow('m3', 3000)], nextCursor: null, headCursor: 'h-3', pageCompleteness: 'complete' };
    });
    await controller.select(GROUP_ID);
    await controller.refresh();
    await controller.refresh();
    expect(groupIds(controller)).toEqual(['m1', 'm2']);
    await controller.refresh();
    expect(calls).toEqual([
      [GROUP_ID, undefined, 'tail'], [GROUP_ID, undefined, 'tail'], [GROUP_ID, undefined, 'tail'], [GROUP_ID, 'h-2', 'after'],
    ]);
    expect(groupIds(controller)).toEqual(['m1', 'm2', 'm3']);
  });

  it('records the queue fallback of a page that the record could not answer', async () => {
    const controller = groupController(async () => ({ entries: [groupRow('q1', 1000)], nextCursor: null, recordAvailable: false, pageCompleteness: 'unknown' }));
    await controller.select(GROUP_ID);
    expect(controller.getSnapshot().entries[GROUP_ID]).toMatchObject({
      historyStatus: 'ready', recordAvailable: false, pageCompleteness: 'unknown',
    });
    expect(groupIds(controller)).toEqual(['q1']);
  });
});

it('preserves loaded older pages and retries their original cursors independently of the tail', async () => {
  const calls: HistoryCall[] = [];
  let released = false;
  const controller = new ConnectedChatController({
    targets: async () => [targetRow()], query: async () => [],
    conversations: async () => ({ entries: [head()], nextCursor: null }),
    history: async (documentId, cursor, mode) => {
      calls.push([documentId, cursor, mode]);
      if (mode === 'after') return { entries: [], nextCursor: null, headCursor: 'h-4', pageCompleteness: 'complete' };
      if (mode === 'tail') return {
        entries: released ? [row('m3', 3000), row('m4', 4000)] : [row('m4', 4000)],
        nextCursor: 'tail-older', headCursor: 'h-4', pageCompleteness: released ? 'complete' : 'syncing',
      };
      if (cursor === 'tail-older') return {
        entries: released ? [row('m1', 1000), row('m2', 2000)] : [row('m2', 2000)],
        nextCursor: released ? 'updated-older' : 'initial-older', pageCompleteness: released ? 'complete' : 'syncing',
      };
      return { entries: [row('m0', 500)], nextCursor: null, pageCompleteness: 'complete' };
    },
    identity: OWNER,
  });
  await controller.start();
  controller.select(TARGET);
  await waitFor(() => expect(targetIds(controller)).toEqual(['m4']));
  await controller.loadMore(TARGET);
  released = true;
  await controller.refresh();
  expect(targetIds(controller)).toEqual(['m2', 'm3', 'm4']);
  await controller.refresh();
  expect(targetIds(controller)).toEqual(['m1', 'm2', 'm3', 'm4']);
  await controller.loadMore(TARGET);
  expect(calls).toEqual([
    [DOCUMENT, undefined, 'tail'], [DOCUMENT, 'tail-older', 'older'], [DOCUMENT, undefined, 'tail'],
    [DOCUMENT, 'tail-older', 'older'], [DOCUMENT, 'h-4', 'after'], [DOCUMENT, 'updated-older', 'older'],
  ]);
  expect(targetIds(controller)).toEqual(['m0', 'm1', 'm2', 'm3', 'm4']);
});

it('subscribes only to the selected document and fences a late direct read and callback after switching to group', async () => {
  let resolveDirect!: (page: HistoryPage) => void;
  const lateDirect = new Promise<HistoryPage>(resolve => { resolveDirect = resolve; });
  const direct = vi.fn<MessageReadApi['history']>()
    .mockResolvedValueOnce({ entries: [row('direct', 1000)], nextCursor: null })
    .mockReturnValue(lateDirect);
  const group = vi.fn<GroupChatReadApi['history']>()
    .mockResolvedValueOnce({ entries: [], nextCursor: null, pageCompleteness: 'complete' })
    .mockResolvedValue({ entries: [groupRow('group', 2000)], nextCursor: null, pageCompleteness: 'complete' });
  const base = capabilities();
  const stops = new Map<string, ReturnType<typeof vi.fn>>();
  const callbacks = new Map<string, Parameters<NonNullable<GuiCapabilities['watchHistory']>>[1]>();
  const watchHistory: NonNullable<GuiCapabilities['watchHistory']> = (id, notify) => {
    callbacks.set(id, notify);
    const stop = vi.fn();
    stops.set(id, stop);
    return stop;
  };
  const caps: GuiCapabilities = { ...base, watchHistory,
    messageRead: { ...base.messageRead!, history: direct }, groupChatRead: { history: group } };
  const view = render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
  expect(await screen.findByText('text-direct')).toBeVisible();
  await act(async () => { callbacks.get(DOCUMENT)?.('history'); });
  expect(direct).toHaveBeenCalledTimes(2);
  view.rerender(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
  await waitFor(() => expect(callbacks.has(GROUP_ID)).toBe(true));
  expect(stops.get(DOCUMENT)).toHaveBeenCalledOnce();
  expect([...callbacks.keys()]).toEqual([DOCUMENT, GROUP_ID]);
  await act(async () => { callbacks.get(GROUP_ID)?.('reset'); });
  expect(await screen.findByText('text-group')).toBeInTheDocument();
  expect(group.mock.calls).toEqual([[GROUP_ID, undefined, 'tail'], [GROUP_ID, undefined, 'tail']]);
  await act(async () => {
    callbacks.get(DOCUMENT)?.('reset');
    resolveDirect({ entries: [row('late-direct', 3000)], nextCursor: null });
  });
  expect(screen.queryByText('text-late-direct')).not.toBeInTheDocument();
  expect(direct).toHaveBeenCalledTimes(2);
});

describe.each(['direct', 'group', 'read-only'] as const)('%s first read with no visible rows', mode => {
  it.each([
    ['syncing', { pageCompleteness: 'syncing' }, SYNCING],
    ['unknown', { pageCompleteness: 'unknown' }, UNKNOWN],
    ['record unavailable', { recordAvailable: false }, QUEUE_ONLY],
  ] as const)('shows the %s notice without claiming empty history', async (_label, flags, notice) => {
    const history = async (): Promise<HistoryPage> => ({ entries: [], nextCursor: null, ...flags });
    const caps = mode === 'group'
      ? capabilities({ groupChatRead: { history } })
      : mode === 'read-only' ? { ...createWebGuiCapabilities(), messageRead: readApi(history) }
        : capabilities({ messageRead: readApi(history) });
    render(<Harness capabilities={caps} route={{ conversationId: mode === 'group' ? GROUP_ID : DOCUMENT }} />);
    expect(await screen.findByText(notice)).toBeVisible();
    expect(screen.queryByText(EMPTY_VIEW)).toBeNull();
    if (mode === 'read-only') expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });
});

describe('ChatView presents the first read of a 1:1 conversation', () => {

  it('shows the confirmed row together with the syncing notice, then the re-read page in time order without the notice', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    try {
      let released = false;
      const calls: HistoryCall[] = [];
      const caps = capabilities({
        messageRead: readApi(async (documentId, cursor, mode) => {
          calls.push([documentId, cursor, mode]);
          return released
            ? { entries: [row('m2', 2000), row('m1', 1000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'complete' }
            : { entries: [row('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
        }),
      });
      render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      const list = screen.getByRole('list', { name: '消息' });
      expect(within(list).getByText('text-m2')).toBeInTheDocument();
      expect(screen.getByText(SYNCING)).toBeInTheDocument();
      expect(within(list).queryByText('text-m1')).not.toBeInTheDocument();
      expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
      released = true;
      await act(() => vi.advanceTimersByTimeAsync(2000));
      expect(within(list).getByText('text-m1')).toBeInTheDocument();
      expect(within(list).getAllByText('text-m1')).toHaveLength(1);
      expect(within(list).getAllByText('text-m2')).toHaveLength(1);
      expect([...list.querySelectorAll('[data-message-id]')].map(node => node.getAttribute('data-message-id'))).toEqual(['m1', 'm2']);
      expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
      expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
      expect(calls).toEqual([[DOCUMENT, undefined, 'tail'], [DOCUMENT, undefined, 'tail']]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the empty history only when the whole visible history is confirmed empty', async () => {
    const caps = capabilities({
      messageRead: readApi(async () => ({ entries: [], nextCursor: null, pageCompleteness: 'complete', recordAvailable: true })),
    });
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText(EMPTY_VIEW)).toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('does not report an older response without pageCompleteness as syncing', async () => {
    const caps = capabilities({
      messageRead: readApi(async () => ({ entries: [row('m1', 1000)], nextCursor: null })),
    });
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText('text-m1')).toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
    expect(screen.getByText(UNKNOWN)).toBeInTheDocument();
  });

  it('shows the queue rows without the syncing notice when the record could not be read', async () => {
    const caps = capabilities({
      messageRead: readApi(async () => ({ entries: [row('q1', 1000)], nextCursor: null, recordAvailable: false, pageCompleteness: 'unknown' })),
    });
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText('text-q1')).toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.getByText(QUEUE_ONLY)).toBeInTheDocument();
  });

  it('keeps the unrecorded-body line distinct from the syncing and queue notices', async () => {
    const caps = capabilities({
      messageRead: readApi(async () => ({
        entries: [row('m1', 1000, { message: '', bodyOmitted: 'too-large' })],
        nextCursor: null, headCursor: 'h-1', pageCompleteness: 'syncing',
      })),
    });
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText(BODY_NOT_RECORDED)).toBeInTheDocument();
    expect(screen.getByText(SYNCING)).toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('shows a refused read of an invisible conversation as a load failure and reveals nothing about it', async () => {
    const caps = capabilities({
      messageRead: readApi(async () => { throw httpFailure('CONVERSATION_NOT_FOUND', 404); }),
    });
    const { container } = render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText('消息读取失败')).toBeInTheDocument();
    expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'error');
    for (const text of [SYNCING, EMPTY_VIEW, QUEUE_ONLY]) expect(screen.queryByText(text)).not.toBeInTheDocument();
    expect(container.textContent).not.toMatch(/text-/);
  });

  it('retries a syncing page at its original cursor with backoff', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    try {
      const calls: HistoryCall[] = [];
      const caps = capabilities({
        messageRead: readApi(async (documentId, cursor, mode) => {
          calls.push([documentId, cursor, mode]);
          return { entries: [row('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
        }),
      });
      render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(calls).toHaveLength(1);
      await act(() => vi.advanceTimersByTimeAsync(2_000));
      await act(() => vi.advanceTimersByTimeAsync(4_000));
      expect(calls.map(call => [call[1], call[2]])).toEqual([[undefined, 'tail'], [undefined, 'tail'], [undefined, 'tail']]);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('ChatView presents the first read of a group conversation', () => {
  function groupPage(history: GroupChatReadApi['history']) {
    return capabilities({ groupChatRead: { history } });
  }

  it('shows the confirmed row with the syncing notice, then the re-read page in time order once each', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    try {
      let released = false;
      const calls: HistoryCall[] = [];
      const caps = groupPage(async (groupId, cursor, mode) => {
        calls.push([groupId, cursor, mode]);
        return released
          ? { entries: [groupRow('m2', 2000), groupRow('m1', 1000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'complete' }
          : { entries: [groupRow('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
      });
      render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      const list = screen.getByRole('list', { name: '消息' });
      expect(within(list).getByText('text-m2')).toBeInTheDocument();
      expect(screen.getByText(SYNCING)).toBeInTheDocument();
      expect(within(list).queryByText('text-m1')).not.toBeInTheDocument();
      released = true;
      await act(() => vi.advanceTimersByTimeAsync(2000));
      expect(within(list).getByText('text-m1')).toBeInTheDocument();
      expect(within(list).getAllByText('text-m1')).toHaveLength(1);
      expect(within(list).getAllByText('text-m2')).toHaveLength(1);
      expect([...list.querySelectorAll('[data-message-id]')].map(node => node.getAttribute('data-message-id'))).toEqual(['m1', 'm2']);
      expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
      expect(calls).toEqual([[GROUP_ID, undefined, 'tail'], [GROUP_ID, undefined, 'tail']]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the empty history only when the whole visible group history is confirmed empty', async () => {
    const caps = groupPage(async () => ({ entries: [], nextCursor: null, pageCompleteness: 'complete', recordAvailable: true }));
    render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
    expect(await screen.findByText(EMPTY_VIEW)).toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('does not report an older group response without pageCompleteness as syncing', async () => {
    const caps = groupPage(async () => ({ entries: [groupRow('m1', 1000)], nextCursor: null }));
    render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText('text-m1')).toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('shows the queue rows without the syncing notice when the group record could not be read', async () => {
    const caps = groupPage(async () => ({ entries: [groupRow('q1', 1000)], nextCursor: null, recordAvailable: false, pageCompleteness: 'unknown' }));
    render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText('text-q1')).toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.getByText(QUEUE_ONLY)).toBeInTheDocument();
  });

  it('says only the local queue is being read when the group record failed and the queue holds nothing', async () => {
    const caps = groupPage(async () => ({ entries: [], nextCursor: null, recordAvailable: false, pageCompleteness: 'unknown' }));
    render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
    expect(await screen.findByText(QUEUE_ONLY)).toBeInTheDocument();
    const list = screen.getByRole('list', { name: '消息' });
    expect(within(list).queryByRole('listitem')).not.toBeInTheDocument();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
  });

  it('keeps the unrecorded-body line and the membership rows distinct from the syncing notice', async () => {
    const caps = groupPage(async () => ({
      entries: [
        groupRow('m1', 500, { messageClass: 'system', message: '', system: { event: 'created', memberId: OWNER } }),
        groupRow('m2', 1000, { message: '', bodyOmitted: 'redacted' }),
      ],
      nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing',
    }));
    render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(within(list).getByText(BODY_NOT_RECORDED)).toBeInTheDocument();
    expect(within(list).getByText('你创建了群聊「release」')).toBeInTheDocument();
    expect(screen.getByText(SYNCING)).toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('shows a refused read of a group the caller left as a load failure and not as an empty history', async () => {
    const caps = groupPage(async () => { throw httpFailure('CONVERSATION_NOT_MEMBER', 403); });
    const { container } = render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
    expect(await screen.findByText('消息读取失败')).toBeInTheDocument();
    expect(screen.getByText('请检查网络连接和群成员资格后重试。')).toBeInTheDocument();
    expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'error');
    for (const text of [SYNCING, EMPTY_VIEW, QUEUE_ONLY]) expect(screen.queryByText(text)).not.toBeInTheDocument();
  });

  it('retries a syncing group page at its original cursor with backoff', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    try {
      const calls: HistoryCall[] = [];
      const caps = groupPage(async (groupId, cursor, mode) => {
        calls.push([groupId, cursor, mode]);
        return { entries: [groupRow('m2', 2000)], nextCursor: null, headCursor: 'h-2', pageCompleteness: 'syncing' };
      });
      render(<Harness capabilities={caps} route={{ conversationId: GROUP_ID }} />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(calls).toHaveLength(1);
      await act(() => vi.advanceTimersByTimeAsync(2_000));
      await act(() => vi.advanceTimersByTimeAsync(4_000));
      expect(calls.map(call => [call[1], call[2]])).toEqual([[undefined, 'tail'], [undefined, 'tail'], [undefined, 'tail']]);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Read-only ChatView presents the first read without a composer', () => {
  function readonlyCaps(
    history: MessageReadApi['history'],
    targets = [targetRow()],
    entries = [head()],
  ): GuiCapabilities {
    return {
      ...createWebGuiCapabilities(),
      chatTargets: async () => targets,
      messageRead: {
        query: async () => [],
        lookup,
        history,
        conversations: async () => ({ entries, nextCursor: null }),
      },
    };
  }

  it('retries syncing only for the selected conversation and discards a late response from the other conversation', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    try {
      let resolveFirst!: (page: HistoryPage) => void;
      const lateFirst = new Promise<HistoryPage>(resolve => { resolveFirst = resolve; });
      const history = vi.fn<MessageReadApi['history']>()
        .mockResolvedValueOnce({ entries: [row('first', 1000)], nextCursor: null, pageCompleteness: 'syncing' })
        .mockReturnValueOnce(lateFirst)
        .mockResolvedValueOnce({ entries: [row('m2', 3000)], nextCursor: null, pageCompleteness: 'syncing' })
        .mockResolvedValue({ entries: [row('m2', 3000), row('m1', 2000), row('m2', 3000)], nextCursor: null, pageCompleteness: 'complete' });
      const caps = readonlyCaps(
        history,
        [targetRow(TARGET, 'worker'), targetRow(OTHER_TARGET, 'other')],
        [head(DOCUMENT, TARGET), head(OTHER_DOCUMENT, OTHER_TARGET)],
      );
      const view = render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      await act(() => vi.advanceTimersByTimeAsync(2000));
      expect(history.mock.calls).toEqual([[DOCUMENT, undefined, 'tail'], [DOCUMENT, undefined, 'tail']]);
      view.rerender(<Harness capabilities={caps} route={{ conversationId: OTHER_DOCUMENT }} />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(screen.getByText(SYNCING)).toBeInTheDocument();
      await act(() => vi.advanceTimersByTimeAsync(2000));
      await act(async () => resolveFirst({ entries: [row('late-first', 4000)], nextCursor: null, pageCompleteness: 'syncing' }));
      const list = screen.getByRole('list', { name: '消息' });
      expect([...list.querySelectorAll('[data-message-id]')].map(item => item.getAttribute('data-message-id'))).toEqual(['m1', 'm2']);
      expect(within(list).getByText('text-m1')).toBeInTheDocument();
      expect(within(list).getByText('text-m2')).toBeInTheDocument();
      expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
      expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
      expect(history.mock.calls).toEqual([
        [DOCUMENT, undefined, 'tail'], [DOCUMENT, undefined, 'tail'],
        [OTHER_DOCUMENT, undefined, 'tail'], [OTHER_DOCUMENT, undefined, 'tail'],
      ]);
      view.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the empty conversation only when the whole visible history is confirmed empty', async () => {
    const caps = readonlyCaps(async () => ({ entries: [], nextCursor: null, pageCompleteness: 'complete', recordAvailable: true }));
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText(EMPTY_VIEW)).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('does not report an older response without pageCompleteness as syncing', async () => {
    const caps = readonlyCaps(async () => ({ entries: [row('m1', 1000)], nextCursor: null }));
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText('text-m1')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('shows the queue rows without the syncing notice when the record could not be read', async () => {
    const caps = readonlyCaps(async () => ({ entries: [row('q1', 1000)], nextCursor: null, recordAvailable: false, pageCompleteness: 'unknown' }));
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText('text-q1')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByText(SYNCING)).not.toBeInTheDocument();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.getByText(QUEUE_ONLY)).toBeInTheDocument();
  });

  it('keeps the unrecorded-body line distinct from the syncing and queue notices', async () => {
    const caps = readonlyCaps(async () => ({
      entries: [row('m1', 1000, { message: '', bodyOmitted: 'too-large' })],
      nextCursor: null, pageCompleteness: 'syncing',
    }));
    render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText(BODY_NOT_RECORDED)).toBeInTheDocument();
    expect(screen.getByText(SYNCING)).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByText(EMPTY_VIEW)).not.toBeInTheDocument();
    expect(screen.queryByText(QUEUE_ONLY)).not.toBeInTheDocument();
  });

  it('shows a refused read of an invisible conversation as a read failure and reveals nothing about it', async () => {
    const caps = readonlyCaps(async () => { throw httpFailure('CONVERSATION_NOT_FOUND', 404); });
    const { container } = render(<Harness capabilities={caps} route={{ conversationId: DOCUMENT }} />);
    expect(await screen.findByText('消息读取失败')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    for (const text of [SYNCING, EMPTY_VIEW, QUEUE_ONLY]) expect(screen.queryByText(text)).not.toBeInTheDocument();
    expect(container.textContent).not.toMatch(/text-/);
  });
});

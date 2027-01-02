/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.7):
 * - These tests pin the first P1 layer: the route names the open conversation (document id, group id, a session's
 *   send id, or a target URI the reducer still writes into `conversationId`), an in-page selection navigates once,
 *   and the recent list and the chat page share one controller per connection.
 * - (layer G, 2026-12-09) The old connected chat page is deleted; the route cases render `ChatView` through
 *   `useChatController`. The new view has no in-page target list (a conversation is opened from the recent list or
 *   the new-chat page), so the old 'navigates once when the user selects in the page' and 'routes a target without a
 *   conversation to its URI' cases are not ported; the route change itself is still read once.
 * - They are jsdom evidence with hand-written ports. They do not prove a real daemon, the Contract Mock world or a
 *   browser; the phone route probe covers the shell in a browser.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { GuiCapabilitiesProvider, createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import {
  ChatView,
  ConnectedRecents,
  recentRows,
  recentTime,
  recentsViewModel,
  chatRouteKey,
  routeForTarget,
  selectionForRoute,
  useChatController,
  useSharedConnectedChat,
} from '../../../src/features/chat';
import type { HistoryPage, MessageReadApi } from '../../../src/features/chat-channels';
import type { GuiRoute } from '../../../src/state/routes';

type ChatRouteRef = { readonly conversationId?: string; readonly targetUri?: string };

function RecentsPage({ capabilities }: { readonly capabilities: GuiCapabilities }) {
  return <ChatView {...useChatController({ capabilities, route: {}, navigate: vi.fn() })} />;
}

const OWNER = 'user:owner';
const WORKER = 'agent:owner:node:worker';
const HELPER = 'agent:owner:node:helper';
const SEND_ID = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOCUMENT = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const GROUP = 'g.cccccccccccccccccccccccccc';

type Entry = HistoryPage['entries'][number];

function message(id: string, text: string): Entry {
  return {
    kind: 'message', messageId: id, conversationId: SEND_ID, from: OWNER, to: WORKER, intent: 'request',
    createdAtMs: 1000, message: text, origin: {}, messageClass: 'interaction',
  };
}

function targetRow(uri: string) {
  return { targetKind: 'agent', targetUri: uri, deliverable: true, actor: uri, status: 'online', displayName: uri.split(':').at(-1) };
}

function world() {
  const calls = { conversations: 0, history: [] as string[] };
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => {
      calls.conversations += 1;
      return { entries: [{ documentId: DOCUMENT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: 3000 }],
        nextCursor: null, recordAvailable: true };
    },
    history: async (documentId) => {
      calls.history.push(documentId);
      return { entries: [message('m-1', '你好 worker')], nextCursor: null, recordAvailable: true };
    },
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(), messageRead: read,
    chatTargets: async () => [targetRow(WORKER), targetRow(HELPER)],
    chatSession: { actor: OWNER, generation: 'one' },
  };
  return { capabilities, calls };
}

describe('route resolution', () => {
  const directory = {
    targetIds: [WORKER, HELPER],
    sessions: [{ documentId: DOCUMENT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: 3000 }],
    groupIds: [GROUP],
  };

  it('resolves each form a chat route can carry', () => {
    expect(selectionForRoute({}, directory)).toEqual({ kind: 'none' });
    expect(selectionForRoute({ conversationId: DOCUMENT }, directory))
      .toEqual({ kind: 'session', peer: WORKER, legacyId: SEND_ID });
    expect(selectionForRoute({ conversationId: SEND_ID }, directory))
      .toEqual({ kind: 'session', peer: WORKER, legacyId: SEND_ID });
    expect(selectionForRoute({ conversationId: GROUP }, directory)).toEqual({ kind: 'group', groupId: GROUP });
    expect(selectionForRoute({ conversationId: HELPER }, directory)).toEqual({ kind: 'target', targetId: HELPER });
    expect(selectionForRoute({ targetUri: HELPER }, directory)).toEqual({ kind: 'target', targetId: HELPER });
  });

  it('leaves a route the directory does not list unresolved instead of guessing', () => {
    expect(selectionForRoute({ conversationId: 'c.unknown' }, directory)).toEqual({ kind: 'unresolved' });
    expect(selectionForRoute({ conversationId: 'g.unknown' }, directory)).toEqual({ kind: 'unresolved' });
    expect(selectionForRoute({ targetUri: 'agent:owner:node:gone' }, directory)).toEqual({ kind: 'unresolved' });
  });

  it('routes a target to its document id when one is known, else to its URI', () => {
    expect(routeForTarget(WORKER, { conversationId: SEND_ID, documentId: null }, directory.sessions))
      .toEqual({ page: 'chat', conversationId: DOCUMENT });
    expect(routeForTarget(WORKER, { conversationId: null, documentId: 'c.fresh' }, []))
      .toEqual({ page: 'chat', conversationId: 'c.fresh' });
    expect(routeForTarget(HELPER, { conversationId: null }, directory.sessions))
      .toEqual({ page: 'chat', targetUri: HELPER });
    expect(routeForTarget(HELPER, undefined, directory.sessions)).toEqual({ page: 'chat', targetUri: HELPER });
  });

  it('retains the selected organisation when resolving an address to a document or a new target', () => {
    const existing = routeForTarget(WORKER, { conversationId: SEND_ID }, directory.sessions, 'org-a');
    expect(existing).toEqual({ page: 'chat', conversationId: DOCUMENT, orgId: 'org-a' });
    expect(routeForTarget(HELPER, undefined, directory.sessions, 'org-a'))
      .toEqual({ page: 'chat', targetUri: HELPER, orgId: 'org-a' });
    expect(chatRouteKey(existing)).not.toBe(chatRouteKey({ ...existing, orgId: 'org-b' }));
  });
});

describe('recent rows', () => {
  it('lists every direct conversation and group newest first, named by the listed target', () => {
    const rows = recentRows({
      targets: [{ id: WORKER, agentId: 'worker-id', displayName: 'Worker', kind: 'agent' } as never],
      sessions: [
        { documentId: DOCUMENT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: 3000 },
        { documentId: 'c.person', conversationId: 'dc.person', peer: 'user:friend', lastMessageAtMs: 1000 },
      ],
      groups: [{ conversationId: GROUP, title: '项目群', memberCount: 3, lastMessageAtMs: 2000 }],
    });
    expect(rows.map(row => [row.conversationId, row.kind, row.title, row.avatar.kind])).toEqual([
      [DOCUMENT, 'direct', 'Worker', 'agent'],
      [GROUP, 'group', '项目群', 'group'],
      ['c.person', 'direct', '联系人', 'person'],
    ]);
  });

  it('keeps loading, error and empty apart and shows rows whenever there are some', () => {
    const empty = { targets: [], sessions: [], groups: [] };
    expect(recentsViewModel(null, null, 0).status).toBe('unavailable');
    expect(recentsViewModel({ ...empty, status: 'loading' }, null, 0).status).toBe('loading');
    expect(recentsViewModel({ ...empty, status: 'error', error: '拒绝' }, null, 0)).toMatchObject({ status: 'error', error: '拒绝' });
    expect(recentsViewModel({ ...empty, status: 'ready' }, null, 0).status).toBe('empty');
    expect(recentsViewModel({ ...empty, status: 'error', groups: [
      { conversationId: GROUP, title: '群', memberCount: 1, lastMessageAtMs: 1 }] }, GROUP, 0))
      .toMatchObject({ status: 'ready', selectedId: GROUP });
  });

  it('formats the time as clock today, 昨天, month/day this year and the full date before', () => {
    const now = new Date(2026, 11, 9, 12, 0).getTime();
    expect(recentTime(new Date(2026, 11, 9, 8, 5).getTime(), now)).toBe('08:05');
    expect(recentTime(new Date(2026, 11, 8, 23, 0).getTime(), now)).toBe('昨天');
    expect(recentTime(new Date(2026, 2, 3).getTime(), now)).toBe('3/3');
    expect(recentTime(new Date(2025, 11, 3).getTime(), now)).toBe('2025/12/3');
  });
});

describe('the chat page follows the route', () => {
  function Page({ capabilities, route, navigate }: {
    readonly capabilities: GuiCapabilities; readonly route: ChatRouteRef; readonly navigate: (route: GuiRoute) => void;
  }) {
    return <ChatView {...useChatController({ capabilities, route, navigate })} />;
  }
  function chat(capabilities: GuiCapabilities, route: ChatRouteRef, onNavigate = vi.fn()) {
    const view = render(<Page capabilities={capabilities} route={route} navigate={onNavigate} />);
    const rerender = (next: ChatRouteRef) => view.rerender(<Page capabilities={capabilities} route={next} navigate={onNavigate} />);
    return { onNavigate, rerender, view };
  }

  it('opens the conversation the route names by document id, without navigating', async () => {
    const { capabilities, calls } = world();
    const { onNavigate } = chat(capabilities, { conversationId: DOCUMENT });
    expect(await within(await screen.findByRole('list', { name: '消息' })).findByText('你好 worker')).toBeVisible();
    expect(calls.history).toEqual([DOCUMENT]);
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it('selects nothing on the landing route', async () => {
    const { capabilities, calls } = world();
    chat(capabilities, {});
    await waitFor(() => expect(calls.conversations).toBeGreaterThan(0));
    expect(screen.queryByRole('list', { name: '消息' })).toBeNull();
    expect(calls.history).toEqual([]);
  });

  it('follows a route change once, without navigating and without reading twice', async () => {
    const { capabilities, calls } = world();
    const { onNavigate, rerender } = chat(capabilities, {});
    await waitFor(() => expect(calls.conversations).toBeGreaterThan(0));
    rerender({ conversationId: DOCUMENT });
    expect(await within(await screen.findByRole('list', { name: '消息' })).findByText('你好 worker')).toBeVisible();
    expect(onNavigate).not.toHaveBeenCalled();
    expect(calls.history).toEqual([DOCUMENT]);
  });

  it.each([
    ['the targetUri 开始对话 writes', { targetUri: WORKER }],
    ['a target id written into conversationId', { conversationId: WORKER }],
  ] as const)('moves %s to the document id', async (_label, route) => {
    const { capabilities, calls } = world();
    const { onNavigate } = chat(capabilities, route);
    await waitFor(() => expect(onNavigate).toHaveBeenCalledWith({ page: 'chat', conversationId: DOCUMENT }));
    expect(onNavigate).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(calls.history).toEqual([DOCUMENT]));
  });

  it('keeps a targetUri route for a target without a conversation', async () => {
    const { capabilities, calls } = world();
    const { onNavigate } = chat(capabilities, { targetUri: HELPER });
    await screen.findByRole('heading', { name: /helper/ });
    expect(onNavigate).not.toHaveBeenCalled();
    expect(calls.history).toEqual([]);
  });

  it('closes the open conversation when the route returns to the landing', async () => {
    const { capabilities } = world();
    const { rerender } = chat(capabilities, { conversationId: DOCUMENT });
    await screen.findByRole('list', { name: '消息' });
    rerender({});
    await waitFor(() => expect(screen.queryByRole('list', { name: '消息' })).toBeNull());
  });
});

describe('returning to conversations after creating a group elsewhere', () => {
  const head = { conversationId: GROUP, title: '同名群', memberCount: 3, lastMessageAtMs: 2000 };
  const other = { ...head, conversationId: 'g.dddddddddddddddddddddddddd' };
  type PageResult = Awaited<ReturnType<MessageReadApi['conversations']>>;

  function directory() {
    const base = world().capabilities;
    const list = vi.fn(base.messageRead!.conversations);
    const caps: GuiCapabilities = { ...base, messageRead: { ...base.messageRead!, conversations: list },
      groupChatRead: { history: async () => ({ entries: [], nextCursor: null }) } };
    const page = (groups = [head], recordAvailable = true, nextCursor: string | null = null): PageResult => ({
      groups, recordAvailable, nextCursor,
      entries: [{ documentId: DOCUMENT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: 3000 }],
    });
    const onOpen = vi.fn();
    function Route({ route }: { readonly route: ChatRouteRef }) {
      return <ChatView {...useChatController({ capabilities: caps, route, navigate: onOpen })} />;
    }
    const tree = (route?: ChatRouteRef) => <GuiCapabilitiesProvider value={caps}>
      <ConnectedRecents capabilities={caps} selectedId={route?.conversationId ?? null} onOpen={onOpen} />
      {route && <Route route={route} />}
    </GuiCapabilitiesProvider>;
    return { caps, list, page, onOpen, tree };
  }

  it('shares the initial read, refreshes on a switch and on return, and keys even same-title groups by conversation', async () => {
    const { tree, onOpen, list, page } = directory();
    const view = render(tree({}));
    const recent = within(await screen.findByRole('navigation', { name: '最近对话' }));
    expect(list).toHaveBeenCalledTimes(1);
    list.mockResolvedValueOnce(page([head], true, 'next')).mockResolvedValueOnce(page([head, other]));
    view.rerender(tree({ conversationId: DOCUMENT }));
    await waitFor(() => expect(recent.getAllByRole('button', { name: /同名群/ })).toHaveLength(2));
    expect(list.mock.calls.slice(1)).toEqual([[undefined, ['direct', 'group']], ['next', ['direct', 'group']]]);
    expect(onOpen).not.toHaveBeenCalled();
    expect(await screen.findByText('你好 worker')).toBeVisible();
    view.rerender(tree());
    list.mockResolvedValueOnce(page([{ ...head, title: '外部新群' }]));
    view.rerender(tree({}));
    fireEvent.click(await recent.findByRole('button', { name: /外部新群/ }));
    expect(onOpen.mock.calls).toEqual([[GROUP]]);
  });

  it.each(['failed', 'partial'])('keeps the list, selection and draft through a %s read, then allows a manual refresh', async kind => {
    const { tree, list, caps, page, onOpen } = directory();
    list.mockResolvedValueOnce(page());
    const view = render(tree({}));
    const recent = within(await screen.findByRole('navigation', { name: '最近对话' }));
    const probe = renderHook(() => useSharedConnectedChat(caps));
    const chat = probe.result.current!;
    if (kind === 'failed') list.mockRejectedValueOnce(new Error('offline'));
    else list.mockResolvedValueOnce(page([], false));
    view.rerender(tree({ conversationId: DOCUMENT }));
    await screen.findByText('你好 worker');
    act(() => chat.setDraft(WORKER, '未发送文本'));
    const retry = await recent.findByRole('button', { name: '重新读取会话列表' });
    expect(recent.getByRole('button', { name: /同名群/ })).toBeVisible();
    list.mockResolvedValueOnce(page([{ ...other, title: '最新群' }]));
    fireEvent.click(retry);
    expect(await recent.findByRole('button', { name: /最新群/ })).toBeVisible();
    expect(recent.queryByRole('button', { name: '重新读取会话列表' })).toBeNull();
    expect(recent.queryByRole('button', { name: /同名群/ })).toBeNull();
    expect(chat.getSnapshot()).toMatchObject({ activeTargetId: WORKER, drafts: { [WORKER]: '未发送文本' } });
    expect(list).toHaveBeenCalledTimes(3);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('clears just the startup directory error when a later list read succeeds', async () => {
    const { tree, caps, list, page } = directory();
    list.mockRejectedValueOnce(new Error('lookup offline')).mockResolvedValueOnce(page());
    render(tree({}));
    expect(await screen.findByText(/会话目录读取失败：lookup offline/)).toBeVisible();
    const chat = renderHook(() => useSharedConnectedChat(caps)).result.current!;
    await act(() => chat.refreshDirectory());
    expect(screen.getByRole('navigation', { name: '最近对话' })).toBeVisible();
    expect(screen.queryByText(/会话目录读取失败/)).toBeNull();
  });

  it.each(['late', 'removed', 'failed'] as const)('retains the newer list when a document lookup is %s', async outcome => {
    const { caps, list, page } = directory();
    const value: GuiCapabilities = { ...caps, messageRead: {
      ...caps.messageRead!, query: async () => [{ messageId: 'm', conversationId: SEND_ID, from: OWNER, to: WORKER, createdAtMs: 1 }],
    } };
    list.mockResolvedValueOnce({ entries: [], nextCursor: null });
    const chat = renderHook(() => useSharedConnectedChat(value)).result.current!;
    await act(() => chat.start());
    let release!: () => void;
    list.mockImplementationOnce(() => new Promise((resolve, reject) => {
      release = () => outcome === 'failed' ? reject(new Error('earlier failure')) : resolve(page());
    }));
    act(() => chat.select(WORKER));
    expect(list).toHaveBeenCalledTimes(2);
    list.mockResolvedValueOnce(outcome === 'removed' ? { ...page([other]), entries: [] } : page([other]));
    await act(() => chat.refreshDirectory());
    await act(async () => { release(); });
    await waitFor(() => expect(chat.getSnapshot().entries[WORKER]?.historyStatus).toBe(outcome === 'removed' ? 'unread' : 'ready'));
    expect(chat.getSnapshot().groups).toEqual([other]);
  });

  it.each([true, false])('keeps the newer document lookup with recordAvailable=%s when an old list arrives', async available => {
    const { caps, list, page } = directory();
    const value: GuiCapabilities = { ...caps, messageRead: {
      ...caps.messageRead!, query: async () => [{ messageId: 'm', conversationId: SEND_ID, from: OWNER, to: WORKER, createdAtMs: 1 }],
    } };
    list.mockResolvedValueOnce({ ...page([head]), entries: [] });
    const chat = renderHook(() => useSharedConnectedChat(value)).result.current!;
    await act(() => chat.start());
    let release!: (reply: PageResult) => void;
    list.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
    const previous = chat.refreshDirectory(GROUP);
    list.mockResolvedValueOnce(page([other], available));
    act(() => chat.select(WORKER));
    await waitFor(() => expect(chat.getSnapshot().entries[WORKER]?.historyStatus).toBe('ready'));
    expect(chat.getSnapshot().entries[WORKER]?.documentId).toBe(DOCUMENT);
    const expected = { groups: available ? [other] : [head, other], groupsUnknown: !available };
    expect(chat.getSnapshot()).toMatchObject(expected);
    await act(async () => { release(page([])); await previous; });
    expect(chat.getSnapshot()).toMatchObject(expected);
    expect(chat.getSnapshot().entries[WORKER]?.documentId).toBe(DOCUMENT);
    list.mockResolvedValueOnce(page([other]));
    await act(() => chat.refreshDirectory(GROUP));
    expect(list).toHaveBeenCalledTimes(4);
    expect(chat.getSnapshot()).toMatchObject({ groups: [other], groupsUnknown: false });
  });

  it('keeps the later refresh if the initial list arrives last', async () => {
    const { caps, list, page } = directory();
    let release!: (reply: PageResult) => void;
    list.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
    const chat = renderHook(() => useSharedConnectedChat(caps)).result.current!;
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1));
    list.mockResolvedValueOnce(page([other]));
    const fresh = chat.refreshDirectory();
    await act(async () => { release(page()); await Promise.all([fresh, chat.start()]); });
    expect(chat.getSnapshot()).toMatchObject({ status: 'ready', groups: [other] });
  });

  it('uses the same in-flight read when opening a newly created group', async () => {
    const { tree, caps, list, page } = directory();
    const view = render(tree());
    const chat = renderHook(() => useSharedConnectedChat(caps)).result.current!;
    await act(() => chat.start());
    let release!: (reply: PageResult) => void;
    list.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
    const created = chat.refreshDirectory(GROUP);
    view.rerender(tree({ conversationId: GROUP }));
    await act(async () => { release(page()); await created; });
    expect(list).toHaveBeenCalledTimes(2);
    expect(chat.getSnapshot().groups).toEqual([head]);
  });

  it.each(['newer', 'generation', 'account'])('ignores a delayed read after a %s change', async kind => {
    const { list, caps, page } = directory();
    const probe = renderHook(value => useSharedConnectedChat(value), { initialProps: caps });
    const chat = probe.result.current!;
    await act(() => chat.start());
    let release!: (reply: PageResult) => void;
    list.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
    const delayed = chat.refreshDirectory();
    if (kind === 'newer') {
      list.mockResolvedValueOnce(page([other]));
      await act(() => chat.refreshDirectory());
    } else {
      probe.rerender({ ...caps, chatSession: { actor: kind === 'generation' ? OWNER : 'user:other', generation: 'two' } });
      await act(() => probe.result.current!.start());
    }
    release(page());
    await act(() => delayed);
    expect(chat.getSnapshot().groups).toEqual(kind === 'newer' ? [other] : []);
    expect(probe.result.current!.getSnapshot().groups).toEqual(kind === 'newer' ? [other] : []);
  });
});

describe('the recent list', () => {
  it('shares one directory read with the chat page and opens a row by its document id', async () => {
    const { capabilities, calls } = world();
    const onOpen = vi.fn();
    render(<GuiCapabilitiesProvider value={capabilities}>
      <ConnectedRecents capabilities={capabilities} selectedId={null} onOpen={onOpen} />
      <RecentsPage capabilities={capabilities} />
    </GuiCapabilitiesProvider>);
    const list = await screen.findByRole('navigation', { name: '最近对话' });
    fireEvent.click(within(list).getByRole('button', { name: /worker/ }));
    expect(onOpen).toHaveBeenCalledWith(DOCUMENT);
    expect(calls.conversations).toBe(1);
  });

  it('keeps the target picker accessible with history only while chat-new is available', async () => {
    const { capabilities } = world();
    const onOpen = vi.fn();
    const onNew = vi.fn();
    const props = { capabilities, selectedId: DOCUMENT, onOpen };
    const view = render(<ConnectedRecents {...props} onNew={onNew} />);
    const list = within(await screen.findByRole('navigation', { name: '最近对话' }));
    fireEvent.click(list.getByRole('button', { name: '新建对话' }));
    expect(onNew).toHaveBeenCalledTimes(1);
    expect(onOpen).not.toHaveBeenCalled();
    view.rerender(<ConnectedRecents {...props} />);
    expect(list.queryByRole('button', { name: '新建对话' })).toBeNull();
    fireEvent.click(list.getByRole('button', { name: /worker/ }));
    expect(onOpen).toHaveBeenCalledWith(DOCUMENT);
  });

  it('shows the empty state, and 新建 only when the caller offers it', async () => {
    const { capabilities } = world();
    const empty: GuiCapabilities = { ...capabilities, messageRead: { ...capabilities.messageRead!,
      conversations: async () => ({ entries: [], nextCursor: null, recordAvailable: true }) } };
    const view = render(<ConnectedRecents capabilities={empty} selectedId={null} onOpen={vi.fn()} />);
    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(screen.queryByRole('button', { name: '新建对话' })).toBeNull();
    view.unmount();
    render(<ConnectedRecents capabilities={empty} selectedId={null} onOpen={vi.fn()} onNew={vi.fn()} />);
    expect(await screen.findByRole('button', { name: '新建对话' })).toBeVisible();
  });

  it('renders nothing without the chat ports', () => {
    const { container } = render(
      <ConnectedRecents capabilities={createWebGuiCapabilities()} selectedId={null} onOpen={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

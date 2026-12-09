/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §2.7):
 * - These tests pin the first P1 layer: the route names the open conversation (document id, group id, a session's
 *   send id, or a target URI the reducer still writes into `conversationId`), an in-page selection navigates once,
 *   and the recent list and the chat page share one controller per connection.
 * - They are jsdom evidence with hand-written ports. They do not prove a real daemon, the Contract Mock world or a
 *   browser; the phone route probe covers the shell in a browser.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { GuiCapabilitiesProvider, createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import {
  ConnectedRecents,
  recentRows,
  recentTime,
  recentsViewModel,
  routeForTarget,
  selectionForRoute,
} from '../../../src/features/chat';
import type { HistoryPage, MessageReadApi } from '../../../src/features/chat-channels';
import { ConnectedChatPage } from '../../../src/pages/ConnectedChatPage';
import type { ChatRoute } from '../../../src/state/routes';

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
  return { targetKind: 'agent', targetUri: uri, deliverable: true, actor: uri, status: 'online' };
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
      ['c.person', 'direct', 'user:friend', 'person'],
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
  function chat(capabilities: GuiCapabilities, route: ChatRoute, onNavigate = vi.fn()) {
    const view = render(<GuiCapabilitiesProvider value={capabilities}>
      <ConnectedChatPage route={route} onNavigate={onNavigate} openedTargetIds={[HELPER]} />
    </GuiCapabilitiesProvider>);
    const rerender = (next: ChatRoute) => view.rerender(<GuiCapabilitiesProvider value={capabilities}>
      <ConnectedChatPage route={next} onNavigate={onNavigate} openedTargetIds={[HELPER]} />
    </GuiCapabilitiesProvider>);
    return { onNavigate, rerender, view };
  }

  it('opens the conversation the route names by document id, without navigating', async () => {
    const { capabilities, calls } = world();
    const { onNavigate } = chat(capabilities, { page: 'chat', conversationId: DOCUMENT });
    expect(await within(await screen.findByRole('log')).findByText('你好 worker')).toBeVisible();
    expect(calls.history).toEqual([DOCUMENT]);
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it('selects nothing on the landing route', async () => {
    const { capabilities, calls } = world();
    chat(capabilities, { page: 'chat' });
    await screen.findByRole('button', { name: /worker/ });
    expect(screen.queryByRole('log')).toBeNull();
    expect(calls.history).toEqual([]);
  });

  it('navigates once when the user selects in the page, and the new route reads nothing twice', async () => {
    const { capabilities, calls } = world();
    const { onNavigate, rerender } = chat(capabilities, { page: 'chat' });
    fireEvent.click(await screen.findByRole('button', { name: /worker/ }));
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(onNavigate).toHaveBeenLastCalledWith({ page: 'chat', conversationId: DOCUMENT });
    rerender({ page: 'chat', conversationId: DOCUMENT });
    expect(await within(await screen.findByRole('log')).findByText('你好 worker')).toBeVisible();
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(calls.history).toEqual([DOCUMENT]);
  });

  it('routes a target without a conversation to its URI', async () => {
    const { capabilities } = world();
    const { onNavigate } = chat(capabilities, { page: 'chat' });
    fireEvent.click(await screen.findByRole('button', { name: /helper/ }));
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(onNavigate).toHaveBeenLastCalledWith({ page: 'chat', targetUri: HELPER });
  });

  it.each([
    ['the targetUri 开始对话 writes', { page: 'chat', targetUri: WORKER }],
    ['a target id the older actions write into conversationId', { page: 'chat', conversationId: WORKER }],
  ] as const)('moves %s to the document id', async (_label, route) => {
    const { capabilities, calls } = world();
    const { onNavigate } = chat(capabilities, route);
    await waitFor(() => expect(onNavigate).toHaveBeenCalledWith({ page: 'chat', conversationId: DOCUMENT }));
    expect(onNavigate).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(calls.history).toEqual([DOCUMENT]));
  });

  it('keeps a targetUri route for a target without a conversation', async () => {
    const { capabilities, calls } = world();
    const { onNavigate } = chat(capabilities, { page: 'chat', targetUri: HELPER });
    await screen.findByRole('heading', { name: /helper/ });
    expect(onNavigate).not.toHaveBeenCalled();
    expect(calls.history).toEqual([]);
  });

  it('closes the open conversation when the route returns to the landing', async () => {
    const { capabilities } = world();
    const { rerender } = chat(capabilities, { page: 'chat', conversationId: DOCUMENT });
    await screen.findByRole('log');
    rerender({ page: 'chat' });
    await waitFor(() => expect(screen.queryByRole('log')).toBeNull());
  });
});

describe('the recent list', () => {
  it('shares one directory read with the chat page and opens a row by its document id', async () => {
    const { capabilities, calls } = world();
    const onOpen = vi.fn();
    render(<GuiCapabilitiesProvider value={capabilities}>
      <ConnectedRecents capabilities={capabilities} selectedId={null} onOpen={onOpen} />
      <ConnectedChatPage route={{}} onNavigate={vi.fn()} />
    </GuiCapabilitiesProvider>);
    const list = await screen.findByRole('navigation', { name: '最近对话' });
    fireEvent.click(within(list).getByRole('button', { name: /worker/ }));
    expect(onOpen).toHaveBeenCalledWith(DOCUMENT);
    expect(calls.conversations).toBe(1);
  });

  it('shows the empty state, and 新对话 only when the caller offers it', async () => {
    const { capabilities } = world();
    const empty: GuiCapabilities = { ...capabilities, messageRead: { ...capabilities.messageRead!,
      conversations: async () => ({ entries: [], nextCursor: null, recordAvailable: true }) } };
    const view = render(<ConnectedRecents capabilities={empty} selectedId={null} onOpen={vi.fn()} />);
    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(screen.queryByRole('button', { name: '新对话' })).toBeNull();
    view.unmount();
    render(<ConnectedRecents capabilities={empty} selectedId={null} onOpen={vi.fn()} onNew={vi.fn()} />);
    expect(await screen.findByRole('button', { name: '新对话' })).toBeVisible();
  });

  it('renders nothing without the chat ports', () => {
    const { container } = render(
      <ConnectedRecents capabilities={createWebGuiCapabilities()} selectedId={null} onOpen={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

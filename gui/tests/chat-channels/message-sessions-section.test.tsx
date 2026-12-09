/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Read-only conversation directory and reader on `ConnectedRecents` + `ChatView` when capabilities provide
 *   `messageRead` without `chatTargets` (and without `chatSend`), replacing the deleted `MessageSessionsSection`.
 * - The participant-scoped directory supplies document ids and peers. The same history and pagination flows run
 *   in read-only mode, and replacing or removing the capability drops the old connection's rows and responses.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { MethodRefusedError } from '../../src/client';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import type { MessageReadApi } from '../../src/features/chat-channels';
import type { ChatRoute } from '../../src/state/routes';

const row = {
  messageId: 'msg-1', conversationId: 'conv-1', sender: 'user:owner',
  recipient: 'agent:owner:node:worker', intent: 'request', createdAtMs: 1000,
};

const entry = {
  kind: 'message' as const, messageId: 'msg-1', conversationId: 'conv-1',
  from: 'user:owner', to: 'agent:owner:node:worker', intent: 'request' as const, createdAtMs: 1000,
  message: 'hello', origin: {},
};

const api = (overrides: Partial<MessageReadApi> = {}): MessageReadApi => ({
  query: async () => [row],
  conversations: async () => ({
    entries: [{ documentId: 'c.conv-1', conversationId: 'conv-1', peer: 'agent:owner:node:worker', lastMessageAtMs: 1000 }],
    nextCursor: null,
  }),
  history: async () => ({ entries: [entry], nextCursor: null }),
  lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  ...overrides,
});

function readonlyCapabilities(messageRead?: MessageReadApi): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    ...(messageRead ? { messageRead } : {}),
  };
}

function ReadonlyHarness({
  capabilities,
  route = {},
  onOpen = () => {},
}: {
  readonly capabilities: GuiCapabilities;
  readonly route?: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
  readonly onOpen?: (conversationId: string) => void;
}) {
  const chat = useChatController({ capabilities, route, navigate: () => {} });
  return <>
    <ConnectedRecents capabilities={capabilities} selectedId={route.conversationId ?? null} onOpen={onOpen} />
    <ChatView {...chat} />
  </>;
}

it('loads durable conversation rows and opens their participant-scoped history without chatTargets or a composer', async () => {
  const history = vi.fn<MessageReadApi['history']>(async () => ({ entries: [entry], nextCursor: null }));
  const capabilities = readonlyCapabilities(api({ history }));
  const onOpen = vi.fn();
  const view = render(<ReadonlyHarness capabilities={capabilities} onOpen={onOpen} />);
  const recents = await screen.findByRole('navigation', { name: '最近对话' });
  fireEvent.click(await within(recents).findByRole('button', { name: /agent:owner:node:worker/ }));
  expect(onOpen).toHaveBeenCalledWith('c.conv-1');
  expect(history).not.toHaveBeenCalled();

  view.rerender(<ReadonlyHarness capabilities={capabilities} route={{ conversationId: 'c.conv-1' }} />);
  expect(await screen.findByText('hello')).toBeVisible();
  expect(history.mock.calls[0]?.[0]).toBe('c.conv-1');
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  expect(screen.queryByRole('button', { name: '打开对象面板' })).toBeNull();
});

it('shows only directory states without fabricating agents and offers no composer', async () => {
  const absent = render(<ReadonlyHarness capabilities={readonlyCapabilities()} />);
  expect(screen.getByText('当前连接不能读取对话。')).toBeInTheDocument();
  expect(screen.queryByRole('navigation', { name: '最近对话' })).toBeNull();
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  expect(screen.queryByRole('button', { name: /agent:owner:node:worker/ })).toBeNull();
  absent.unmount();

  const empty = render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    conversations: async () => ({ entries: [], nextCursor: null }),
  }))} />);
  expect(await screen.findByText('还没有对话')).toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  expect(screen.queryByRole('button', { name: /agent:owner:node:worker/ })).toBeNull();
  empty.unmount();

  render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    conversations: async () => { throw new Error('offline'); },
  }))} />);
  expect(await screen.findByText('会话目录读取失败：offline')).toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
});

it('shows no directory error when the daemon has no conversation directory method', async () => {
  render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    conversations: async () => { throw new MethodRefusedError('conversations.list', 'GUI_CAPABILITY_UNAVAILABLE'); },
  }))} />);
  expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
  expect(screen.queryByText(/会话目录读取失败|历史会话目录/)).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
});

it('shows history failure without inventing a message when reading a direct conversation without chatTargets', async () => {
  render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    history: async () => { throw new Error('offline'); },
  }))} route={{ conversationId: 'c.conv-1' }} />);
  expect(await screen.findByText('历史消息读取失败：offline')).toBeVisible();
  expect(screen.queryByRole('list', { name: '消息' })).toBeNull();
});

it('passes the history cursor and retains the existing page when loading more without chatTargets', async () => {
  const history = vi.fn<MessageReadApi['history']>(async (_document, cursor) => cursor === 'older'
    ? { entries: [{ ...entry, messageId: 'older-1', createdAtMs: 1, message: 'earlier' }], nextCursor: null }
    : { entries: [entry], nextCursor: 'older' });
  render(<ReadonlyHarness capabilities={readonlyCapabilities(api({ history }))} route={{ conversationId: 'c.conv-1' }} />);
  expect(await screen.findByText('hello')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '加载更多消息' }));
  expect(await screen.findByText('earlier')).toBeVisible();
  expect(screen.getByText('hello')).toBeVisible();
  expect(history.mock.calls.some(([document, cursor]) => document === 'c.conv-1' && cursor === 'older')).toBe(true);
});

it('opens the listed document for the exact peer even when two peers share a legacy id', async () => {
  const history = vi.fn<MessageReadApi['history']>(async () => ({ entries: [entry], nextCursor: null }));
  const capabilities = readonlyCapabilities(api({
    conversations: async () => ({ entries: [
      { documentId: 'c.conv-1', conversationId: 'conv-1', peer: 'agent:owner:node:worker', lastMessageAtMs: 1000 },
      { documentId: 'c.other-1', conversationId: 'conv-1', peer: 'agent:owner:node:other', lastMessageAtMs: 2000 },
    ], nextCursor: null }),
    history,
  }));
  render(<ReadonlyHarness capabilities={capabilities} route={{ conversationId: 'c.conv-1' }} />);
  expect(await screen.findByText('hello')).toBeVisible();
  expect(history.mock.calls[0]?.[0]).toBe('c.conv-1');
});

it('pages through older conversations with the directory cursor without listing peers as agents', async () => {
  const cursors: Array<string | undefined> = [];
  render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    conversations: async cursor => {
      cursors.push(cursor);
      return cursor
        ? { entries: [{ documentId: 'c.conv-old', conversationId: 'conv-old', peer: 'agent:owner:node:old', lastMessageAtMs: 500 }], nextCursor: null }
        : { entries: [{ documentId: 'c.conv-1', conversationId: 'conv-1', peer: 'agent:owner:node:worker', lastMessageAtMs: 1000 }], nextCursor: 'next-page' };
    },
  }))} />);
  await waitFor(() => expect(cursors).toEqual([undefined, 'next-page']));
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
});

it.each(['resolve', 'reject'] as const)('ignores stale directory pagination after capability switch (%s)', async outcome => {
  let finish!: (page: Awaited<ReturnType<MessageReadApi['conversations']>>) => void;
  let fail!: (error: Error) => void;
  let secondPageRequested!: () => void;
  const requested = new Promise<void>(resolve => { secondPageRequested = resolve; });
  const oldApi = api({
    conversations: cursor => cursor
      ? new Promise((resolve, reject) => { finish = resolve; fail = reject; secondPageRequested(); })
      : Promise.resolve({ entries: [{ documentId: 'c.old', conversationId: 'old', peer: 'old-peer', lastMessageAtMs: 1 }], nextCursor: 'more' }),
  });
  let newReads = 0;
  const newApi = api({
    conversations: async () => {
      newReads += 1;
      return { entries: [{ documentId: 'c.new', conversationId: 'new', peer: 'new-peer', lastMessageAtMs: 2 }], nextCursor: null };
    },
  });
  const view = render(<ReadonlyHarness capabilities={readonlyCapabilities(oldApi)} />);
  await requested;
  view.rerender(<ReadonlyHarness capabilities={readonlyCapabilities(newApi)} />);
  await waitFor(() => expect(newReads).toBeGreaterThanOrEqual(1));
  await act(async () => {
    if (outcome === 'resolve') finish({ entries: [{ documentId: 'c.late', conversationId: 'late', peer: 'late-peer', lastMessageAtMs: 0 }], nextCursor: null });
    else fail(new Error('stale failure'));
  });
  expect(screen.queryByText(/stale failure|late-peer/)).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
});

it.each(['resolve', 'reject'] as const)('ignores stale history pagination after a read capability switch (%s)', async outcome => {
  type Page = Awaited<ReturnType<MessageReadApi['history']>>;
  let finish!: (page: Page) => void;
  let fail!: (error: Error) => void;
  const older = new Promise<Page>((resolve, reject) => { finish = resolve; fail = reject; });
  const oldApi = api({ history: async (_document, cursor) => cursor === 'older'
    ? older
    : { entries: [entry], nextCursor: 'older' } });
  const newApi = api({ history: async () => ({ entries: [{ ...entry, message: 'current connection' }], nextCursor: null }) });
  const route = { conversationId: 'c.conv-1' };
  const view = render(<ReadonlyHarness capabilities={readonlyCapabilities(oldApi)} route={route} />);
  expect(await screen.findByText('hello')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: '加载更多消息' }));
  view.rerender(<ReadonlyHarness capabilities={readonlyCapabilities(newApi)} route={route} />);
  expect(await screen.findByText('current connection')).toBeVisible();
  await act(async () => {
    if (outcome === 'resolve') finish({ entries: [{ ...entry, messageId: 'old-entry', message: 'stale page' }], nextCursor: null });
    else fail(new Error('stale history failure'));
  });
  expect(screen.queryByText(/stale page|stale history failure/)).toBeNull();
  expect(screen.queryByText('hello')).toBeNull();
});

it('hides direct conversation history immediately when messageRead is removed without chatTargets', async () => {
  const route = { conversationId: 'c.conv-1' };
  const view = render(<ReadonlyHarness capabilities={readonlyCapabilities(api())} route={route} />);
  expect(await screen.findByText('hello')).toBeVisible();
  view.rerender(<ReadonlyHarness capabilities={readonlyCapabilities()} route={route} />);
  expect(screen.queryByRole('list', { name: '消息' })).toBeNull();
  expect(screen.queryByText('hello')).toBeNull();
});

it('clears the read-only directory state immediately when messageRead is removed', async () => {
  const view = render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    conversations: async () => ({ entries: [], nextCursor: null }),
  }))} />);
  expect(await screen.findByText('还没有对话')).toBeInTheDocument();
  view.rerender(<ReadonlyHarness capabilities={readonlyCapabilities()} />);
  expect(screen.getByText('当前连接不能读取对话。')).toBeInTheDocument();
  expect(screen.queryByText('还没有对话')).toBeNull();
});

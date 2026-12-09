/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Read-only conversation directory and reader on `ConnectedRecents` + `ChatView` when capabilities provide
 *   `messageRead` without `chatTargets` (and without `chatSend`), replacing the deleted `MessageSessionsSection`.
 * - Gaps tracked via `it.todo`: `shared-connected-chat.ts` passes `NO_TARGETS` (`[]`) when `chatTargets` is absent,
 *   but `ConnectedChatController.readDirectory` filters `sessions` by `this.eligible` and `select()` returns early
 *   when `snapshot.targets` is empty, so direct conversations returned by `conversations.list` cannot currently be
 *   listed in `ConnectedRecents` or opened in `ChatView` without `chatTargets`.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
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
}: {
  readonly capabilities: GuiCapabilities;
  readonly route?: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
}) {
  const chat = useChatController({ capabilities, route, navigate: () => {} });
  return <>
    <ConnectedRecents capabilities={capabilities} selectedId={route.conversationId ?? null} onOpen={() => {}} />
    <ChatView {...chat} />
  </>;
}

it.todo('loads durable conversation rows and opens their participant-scoped history without chatTargets or a composer');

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

it.todo('shows history failure without inventing a message when reading a direct conversation without chatTargets');

it.todo('uses capabilities.messageRead without chatTargets to list and read conversations with no composer');

it.todo('passes the history cursor and keeps earlier messages when loading more without chatTargets');

it.todo('opens a settled inbound conversation by exact peer without chatTargets');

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

it.todo('ignores stale history pagination after a capability switch without chatTargets (resolve)');

it.todo('ignores stale history pagination after a capability switch without chatTargets (reject)');

it.todo('hides direct conversation history immediately when messageRead is removed without chatTargets');

it('clears the read-only directory state immediately when messageRead is removed', async () => {
  const view = render(<ReadonlyHarness capabilities={readonlyCapabilities(api({
    conversations: async () => ({ entries: [], nextCursor: null }),
  }))} />);
  expect(await screen.findByText('还没有对话')).toBeInTheDocument();
  view.rerender(<ReadonlyHarness capabilities={readonlyCapabilities()} />);
  expect(screen.getByText('当前连接不能读取对话。')).toBeInTheDocument();
  expect(screen.queryByText('还没有对话')).toBeNull();
});

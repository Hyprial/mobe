/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Direct-chat recovery on the one `ChatView` driven by `useChatController`: an unsettled tab-local operation key
 *   stays actionable on the landing route and across target switches with key lookup and explicit abandon only,
 *   never auto-resends, preserves drafts after abandon, keeps late lookup results bound to their owning target,
 *   and offers one retry when the chat target directory fails to load.
 * - An unsettled key disables sending, including submission with Enter.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, useChatController } from '../../src/features/chat';
import {
  CHAT_SEND_RECOVERY_UNKNOWN_NOTICE,
  CONNECTED_CHAT_RECOVERY_PENDING_NOTICE,
  createChatSendApi,
  type ChatSendParams,
  type ChatSendStorage,
  type MessageReadApi,
} from '../../src/features/chat-channels';
import type { ChatRoute } from '../../src/state/routes';

const targetUri = 'agent:owner:node:worker';
const otherUri = 'agent:owner:node:reviewer';
const key = 'k'.repeat(43);

function memory(initial: string | null) {
  let value = initial;
  const storage: ChatSendStorage = {
    getItem: () => value,
    setItem: (_name, next) => { value = next; },
    removeItem: () => { value = null; },
  };
  return { storage, read: () => value };
}

const read: MessageReadApi = {
  query: async () => [],
  history: async () => ({ entries: [], nextCursor: null }),
  lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  conversations: async () => ({ entries: [], nextCursor: null }),
};

function capabilities(send: ReturnType<typeof createChatSendApi>): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatSend: send,
    chatTargets: async () => [{
      targetUri, targetKind: 'agent', deliverable: true, actor: targetUri,
    }],
    chatSession: { actor: 'user:owner', generation: 'generation-1' },
  };
}

function Harness({
  capabilities: caps,
  route = {},
}: {
  readonly capabilities: GuiCapabilities;
  readonly route?: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
}) {
  const chat = useChatController({ capabilities: caps, route, navigate: () => {} });
  return <ChatView {...chat} />;
}

it('keeps the unsettled key actionable on the page before any target is selected', async () => {
  const sent: ChatSendParams[] = [];
  const { storage, read: readKey } = memory(key);
  const send = createChatSendApi({
    send: async params => { sent.push(params); return {}; },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage });
  const { container } = render(<Harness capabilities={capabilities(send)} route={{}} />);

  expect(await screen.findByText(CHAT_SEND_RECOVERY_UNKNOWN_NOTICE)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '查询原消息结果' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '放弃该操作键' })).toBeEnabled();
  expect(sent).toEqual([]);
  expect(readKey()).toBe(key);
  expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'landing');
});

it('abandons the key only on the owner action, without dispatching or claiming failure', async () => {
  const sent: ChatSendParams[] = [];
  const { storage, read: readKey } = memory(key);
  const send = createChatSendApi({
    send: async params => { sent.push(params); return {}; },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage });
  render(<Harness capabilities={capabilities(send)} route={{}} />);

  fireEvent.click(await screen.findByRole('button', { name: '放弃该操作键' }));

  await waitFor(() => expect(readKey()).toBeNull());
  expect(sent).toEqual([]);
  expect(screen.getByText('已放弃本地恢复键；本次没有重发，也不代表那次发送失败。')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '查询原消息结果' })).not.toBeInTheDocument();
});

it('does not show a recovery row when the tab holds no key', async () => {
  const { storage } = memory(null);
  const send = createChatSendApi({
    send: async () => ({}),
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage });
  const { container } = render(<Harness capabilities={capabilities(send)} route={{}} />);

  expect(await screen.findByText('选择一个对话')).toBeInTheDocument();
  expect(container.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-status', 'landing');
  expect(screen.queryByText(CHAT_SEND_RECOVERY_UNKNOWN_NOTICE)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '放弃该操作键' })).not.toBeInTheDocument();
});

it('states the unknown outcome once and keeps it actionable without resending', async () => {
  const sent: ChatSendParams[] = [];
  const { storage } = memory(null);
  const send = createChatSendApi({
    send: async params => { sent.push(params); throw new Error('lost response'); },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage, randomBytes: () => new Uint8Array(32).fill(5) });
  const caps: GuiCapabilities = {
    ...capabilities(send),
    messageRead: {
      ...read,
      query: async view => view === 'inbox'
        ? [{ messageId: 'm1', conversationId: 'c1', from: 'user:owner', to: targetUri, createdAtMs: 1 }]
        : [],
      history: async () => ({
        entries: [{ kind: 'message', messageId: 'm1', conversationId: 'c1', from: 'user:owner',
          to: targetUri, intent: 'request', createdAtMs: 1, message: 'hi', origin: {} }],
        nextCursor: null,
      }),
    },
  };
  render(<Harness capabilities={caps} route={{ targetUri }} />);

  const box = await screen.findByRole('textbox', { name: '发消息' });
  fireEvent.change(box, { target: { value: 'hello' } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));

  await waitFor(() => expect(screen.getByText('发送结果未知；不会自动重发，可用该操作键手动查询。')).toBeInTheDocument());
  expect(screen.getAllByText('发送结果未知；不会自动重发，可用该操作键手动查询。')).toHaveLength(1);
  expect(screen.getByRole('button', { name: '查询原消息结果' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '放弃该操作键' })).toBeEnabled();
  expect(screen.getByRole('button', { name: '发送' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  fireEvent.keyDown(box, { key: 'Enter' });
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(box).toHaveValue('hello');
});

it('offers one retry for a failed chat directory read instead of a dead page', async () => {
  let attempts = 0;
  const { storage } = memory(null);
  const send = createChatSendApi({
    send: async () => ({}),
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage });
  const base = capabilities(send);
  const failing: GuiCapabilities = {
    ...base,
    chatTargets: async kind => {
      if (kind === 'user') return [];
      attempts += 1;
      if (attempts === 1) throw new Error('READ_FAILED');
      return [{ targetUri, targetKind: 'agent', deliverable: true, actor: targetUri, displayName: 'worker' }];
    },
  };
  render(<Harness capabilities={failing} route={{ targetUri }} />);

  expect(await screen.findByText(/聊天对象读取失败/)).toBeInTheDocument();
  const retry = screen.getByRole('button', { name: '重试' });
  expect(screen.getAllByRole('button', { name: '重试' })).toHaveLength(1);
  fireEvent.click(retry);
  await waitFor(() => expect(attempts).toBe(2));
  expect(await screen.findByRole('textbox', { name: '发消息' })).toBeInTheDocument();
  expect(screen.queryByText(/聊天对象读取失败/)).not.toBeInTheDocument();
});

it.each([
  ['open chat', { targetUri }],
  ['landing', {}],
] as const)('restores focus after the owner abandons the key on %s', async (page, route) => {
  const { storage } = memory(key);
  const send = createChatSendApi({
    send: async () => ({}),
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage });
  render(<Harness capabilities={capabilities(send)} route={route} />);
  const abandon = await screen.findByRole('button', { name: '放弃该操作键' });
  abandon.focus();
  expect(abandon).toHaveFocus();
  fireEvent.click(abandon);
  expect(abandon).not.toBeInTheDocument();
  if (page === 'open chat') {
    expect(await screen.findByRole('textbox', { name: '发消息' })).toHaveFocus();
  } else {
    expect(document.querySelector('[data-page="chat"]')).toHaveFocus();
  }
});

it('unblocks sending after the owner abandons a selected-target unknown send', async () => {
  let fail = true;
  const sent: ChatSendParams[] = [];
  const { storage } = memory(null);
  const send = createChatSendApi({
    send: async params => {
      sent.push(params);
      if (fail) throw new Error('lost response');
      return {
        ok: true, operationId: params.idempotencyKey, conversationId: params.conversationId ?? 'c1',
        messageId: 'm2', deliveries: [{ target: targetUri, messageId: 'm2' }],
      };
    },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage, randomBytes: () => new Uint8Array(32).fill(5) });
  const caps: GuiCapabilities = {
    ...capabilities(send),
    messageRead: {
      ...read,
      query: async view => view === 'inbox'
        ? [{ messageId: 'm1', conversationId: 'c1', from: 'user:owner', to: targetUri, createdAtMs: 1 }]
        : [],
      history: async () => ({
        entries: [{ kind: 'message', messageId: 'm1', conversationId: 'c1', from: 'user:owner',
          to: targetUri, intent: 'request', createdAtMs: 1, message: 'hi', origin: {} }],
        nextCursor: null,
      }),
    },
  };
  render(<Harness capabilities={caps} route={{ targetUri }} />);

  const box = await screen.findByRole('textbox', { name: '发消息' });
  fireEvent.change(box, { target: { value: 'hello' } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));

  await waitFor(() => expect(screen.getByText('发送结果未知；不会自动重发，可用该操作键手动查询。')).toBeInTheDocument());
  expect(sent).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(sent).toHaveLength(1));

  fireEvent.click(screen.getByRole('button', { name: '放弃该操作键' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: '放弃该操作键' })).not.toBeInTheDocument());
  expect(box).toHaveValue('hello');
  expect(sent).toHaveLength(1);

  fail = false;
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(sent).toHaveLength(2));
});

it('unblocks the target whose unknown send was abandoned from another target route', async () => {
  let fail = true;
  const sent: ChatSendParams[] = [];
  const { storage, read: readKey } = memory(null);
  const send = createChatSendApi({
    send: async params => {
      sent.push(params);
      if (fail) throw new Error('lost response');
      return {
        ok: true, operationId: params.idempotencyKey, conversationId: params.conversationId ?? 'c1',
        messageId: 'm3', deliveries: [{ target: targetUri, messageId: 'm3' }],
      };
    },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage, randomBytes: () => new Uint8Array(32).fill(5) });
  const caps: GuiCapabilities = {
    ...capabilities(send),
    chatTargets: async () => [
      { targetUri, targetKind: 'agent', deliverable: true, actor: targetUri, displayName: 'worker' },
      { targetUri: otherUri, targetKind: 'agent', deliverable: true, actor: otherUri, displayName: 'reviewer' },
    ],
    messageRead: {
      ...read,
      query: async view => view === 'inbox'
        ? [{ messageId: 'm1', conversationId: 'c1', from: 'user:owner', to: targetUri, createdAtMs: 1 },
          { messageId: 'm2', conversationId: 'c2', from: 'user:owner', to: otherUri, createdAtMs: 2 }]
        : [],
      history: async () => ({ entries: [], nextCursor: null }),
    },
  };
  const view = render(<Harness capabilities={caps} route={{ targetUri }} />);

  fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: 'hello A' } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));

  await waitFor(() => expect(screen.getByText('发送结果未知；不会自动重发，可用该操作键手动查询。')).toBeInTheDocument());
  expect(sent).toHaveLength(1);

  view.rerender(<Harness capabilities={caps} route={{ targetUri: otherUri }} />);
  expect(await screen.findByRole('heading', { name: 'reviewer' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '放弃该操作键' }));
  await waitFor(() => expect(readKey()).toBeNull());
  expect(sent).toHaveLength(1);

  view.rerender(<Harness capabilities={caps} route={{ targetUri }} />);
  const box = await screen.findByRole('textbox', { name: '发消息' });
  expect(box).toHaveValue('hello A');
  expect(screen.queryByText('发送结果未知；不会自动重发，可用该操作键手动查询。')).not.toBeInTheDocument();
  expect(sent).toHaveLength(1);

  fail = false;
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(sent).toHaveLength(2));
});

it('keeps a late key lookup result on its owning target after the owner switches', async () => {
  let fail = true;
  let finishLookup!: (value: unknown) => void;
  let markLookup!: () => void;
  const lookupStarted = new Promise<void>(resolve => { markLookup = resolve; });
  const sent: ChatSendParams[] = [];
  const { storage, read: readKey } = memory(null);
  const send = createChatSendApi({
    send: async params => {
      sent.push(params);
      if (fail) throw new Error('lost response');
      return {
        ok: true, operationId: params.idempotencyKey, conversationId: params.conversationId ?? 'c1',
        messageId: 'm3', deliveries: [{ target: targetUri, messageId: 'm3' }],
      };
    },
    keyLookup: () => new Promise(resolve => { finishLookup = resolve; markLookup(); }),
  }, { storage, randomBytes: () => new Uint8Array(32).fill(5) });
  const caps: GuiCapabilities = {
    ...capabilities(send),
    chatTargets: async () => [
      { targetUri, targetKind: 'agent', deliverable: true, actor: targetUri, displayName: 'worker' },
      { targetUri: otherUri, targetKind: 'agent', deliverable: true, actor: otherUri, displayName: 'reviewer' },
    ],
    messageRead: {
      ...read,
      query: async view => view === 'inbox'
        ? [{ messageId: 'm1', conversationId: 'c1', from: 'user:owner', to: targetUri, createdAtMs: 1 },
          { messageId: 'm2', conversationId: 'c2', from: 'user:owner', to: otherUri, createdAtMs: 2 }]
        : [],
      history: async () => ({ entries: [], nextCursor: null }),
    },
  };
  const view = render(<Harness capabilities={caps} route={{ targetUri }} />);

  fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: 'hello A' } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(screen.getByText('发送结果未知；不会自动重发，可用该操作键手动查询。')).toBeInTheDocument());
  expect(sent).toHaveLength(1);

  fireEvent.click(screen.getByRole('button', { name: '查询原消息结果' }));
  await lookupStarted;
  view.rerender(<Harness capabilities={caps} route={{ targetUri: otherUri }} />);
  expect(await screen.findByRole('heading', { name: 'reviewer' })).toBeInTheDocument();
  finishLookup({ status: 'unknown', reason: 'not-found' });

  expect(await screen.findByText(CHAT_SEND_RECOVERY_UNKNOWN_NOTICE)).toBeInTheDocument();
  expect(screen.queryByText(CONNECTED_CHAT_RECOVERY_PENDING_NOTICE)).not.toBeInTheDocument();
  expect(readKey()).not.toBeNull();
  expect(sent).toHaveLength(1);

  fireEvent.click(screen.getByRole('button', { name: '放弃该操作键' }));
  await waitFor(() => expect(readKey()).toBeNull());
  view.rerender(<Harness capabilities={caps} route={{ targetUri }} />);
  const box = await screen.findByRole('textbox', { name: '发消息' });
  expect(box).toHaveValue('hello A');
  expect(sent).toHaveLength(1);

  fail = false;
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(sent).toHaveLength(2));
});

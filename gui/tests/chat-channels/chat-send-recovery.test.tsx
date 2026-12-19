/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Direct-chat send, key storage failure, refresh recovery and non-canonical target refusal driven through
 *   `capabilities.chatSend` + `capabilities.chatSession.actor` on `useChatController` + `ChatView`.
 * - The tab-local recovery key and in-flight receipts follow the trusted session scope.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, useChatController } from '../../src/features/chat';
import {
  CHAT_SEND_OPERATION_KEY_NAME,
  createChatSendApi,
  type ChatSendApi,
  type ChatSendParams,
  type ChatSendStorage,
  type MessageReadApi,
} from '../../src/features/chat-channels';
import type { ChatRoute, GuiRoute } from '../../src/state/routes';

const TARGET = { uri: 'agent:owner:node:worker', displayName: 'worker' };
const CONVERSATION = 'conversation-1';
const DOCUMENT = 'c.conversationoneaaaaaaaaaaa';
const RECOVERED_CONVERSATION = 'conversation-9';
const RECOVERED_DOCUMENT = 'c.conversationnineaaaaaaaaaa';

function memoryStorage(initial: Record<string, string> = {}) {
  const values = new Map<string, string>(Object.entries(initial));
  const storage: ChatSendStorage = {
    getItem: (name) => values.get(name) ?? null,
    setItem(name, value) { values.set(name, value); },
    removeItem(name) { values.delete(name); },
  };
  return { storage, values };
}

function frozenPort(send: (params: ChatSendParams) => Promise<unknown>, keyLookup?: () => Promise<unknown>) {
  const calls: Array<{ method: string; params: unknown }> = [];
  return {
    calls,
    port: {
      async send(params: ChatSendParams) { calls.push({ method: 'message.send', params }); return send(params); },
      async keyLookup(params: { operationKey: string }) {
        calls.push({ method: 'message.send.key_lookup', params });
        return keyLookup ? keyLookup() : { status: 'unknown', reason: 'not-found' };
      },
    },
  };
}

function acceptedSend(params: ChatSendParams) {
  return {
    ok: true, operationId: params.idempotencyKey, conversationId: params.conversationId, messageId: 'message-1',
    deliveries: [{ target: TARGET.uri, messageId: 'message-1', accepted: true }],
  };
}

function buildCapabilities({
  chatSend,
  actor = 'user:owner',
  targetUri = TARGET.uri,
  conversations = [{ documentId: DOCUMENT, conversationId: CONVERSATION, peer: TARGET.uri, lastMessageAtMs: 1000 }],
}: {
  readonly chatSend?: ChatSendApi;
  readonly actor?: string;
  readonly targetUri?: string;
  readonly conversations?: readonly { documentId: string; conversationId: string; peer: string; lastMessageAtMs: number }[];
} = {}): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({ entries: [...conversations], nextCursor: null }),
    history: async () => ({ entries: [], nextCursor: null }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => [{
      targetKind: 'agent', targetUri, deliverable: true, actor: targetUri, status: 'online',
    }],
    ...(chatSend ? { chatSend } : {}),
    chatSession: { actor, generation: 'one' },
  };
}

function Harness({
  capabilities,
  route,
  navigate = () => {},
}: {
  readonly capabilities: GuiCapabilities;
  readonly route: Pick<ChatRoute, 'conversationId' | 'targetUri'>;
  readonly navigate?: (next: GuiRoute) => void;
}) {
  const chat = useChatController({ capabilities, route, navigate });
  return <ChatView {...chat} />;
}

async function typeAndSend(text = 'hello agent') {
  const input = await screen.findByRole('textbox', { name: '发消息' });
  fireEvent.change(input, { target: { value: text } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  return input;
}

it('renders no send surface when no send capability is injected', async () => {
  render(<Harness capabilities={buildCapabilities()} route={{ conversationId: DOCUMENT }} />);
  expect(await screen.findByText('当前连接不能发消息，只能查看。')).toBeInTheDocument();
  expect(screen.queryByText(/暂不可用/)).not.toBeInTheDocument();
  expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
});

it('sends one canonical target through the injected adapter and records acceptance without claiming delivery', async () => {
  const { storage, values } = memoryStorage();
  const { calls, port } = frozenPort(async (params) => acceptedSend(params));
  const api = createChatSendApi(port, { storage, randomBytes: () => new Uint8Array(32).fill(4) });
  render(<Harness capabilities={buildCapabilities({ chatSend: api })} route={{ conversationId: DOCUMENT }} />);
  const input = await typeAndSend();
  expect(await screen.findByText('hello agent')).toBeInTheDocument();
  expect(calls).toHaveLength(1);
  const sent = calls[0].params as ChatSendParams;
  expect(sent.to).toEqual([TARGET.uri]);
  expect(sent.conversationId).toBe(CONVERSATION);
  expect(sent.message).toBe('hello agent');
  expect(sent.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{43}$/);
  expect(values.has(CHAT_SEND_OPERATION_KEY_NAME)).toBe(false);
  expect(input).toHaveValue('');
  expect(screen.queryByText(/消息已送达/)).not.toBeInTheDocument();
});

it('shows the store failure and dispatches nothing when the key cannot be saved', async () => {
  const throwing: ChatSendStorage = {
    getItem: () => null,
    setItem() { throw new Error('quota'); },
    removeItem() { return; },
  };
  const { calls, port } = frozenPort(async (params) => acceptedSend(params));
  const api = createChatSendApi(port, { storage: throwing, randomBytes: () => new Uint8Array(32).fill(4) });
  render(<Harness capabilities={buildCapabilities({ chatSend: api })} route={{ conversationId: DOCUMENT }} />);
  await typeAndSend();
  expect(await screen.findByRole('alert')).toHaveTextContent('无法保存恢复键，发送未开始。');
  expect(calls).toHaveLength(0);
});

it('recovers after a refresh with only the stored key and opens the recorded conversation', async () => {
  const { storage, values } = memoryStorage({ [CHAT_SEND_OPERATION_KEY_NAME]: 'k'.repeat(43) });
  const { calls, port } = frozenPort(
    async (params) => acceptedSend(params),
    async () => ({
      status: 'accepted', commandId: 'k'.repeat(43),
      conversationId: RECOVERED_CONVERSATION, messageId: 'message-9',
    }),
  );
  const api = createChatSendApi(port, { storage });
  const navigate = vi.fn();
  const caps = buildCapabilities({
    chatSend: api,
    conversations: [
      { documentId: RECOVERED_DOCUMENT, conversationId: RECOVERED_CONVERSATION, peer: TARGET.uri, lastMessageAtMs: 2000 },
      { documentId: DOCUMENT, conversationId: CONVERSATION, peer: TARGET.uri, lastMessageAtMs: 1000 },
    ],
  });
  render(<Harness capabilities={caps} route={{ targetUri: TARGET.uri }} navigate={navigate} />);
  expect(await screen.findByText('该操作键已有持久发送记录；不表示对方收到，也不能证明原文与丢失输入完全一致。')).toBeInTheDocument();
  expect(await screen.findByText('实时消息更新已中断。')).toBeVisible();
  expect(calls).toEqual([{ method: 'message.send.key_lookup', params: { operationKey: 'k'.repeat(43) } }]);
  expect(calls.some(call => call.method === 'message.send')).toBe(false);
  expect(values.has(CHAT_SEND_OPERATION_KEY_NAME)).toBe(false);
  await waitFor(() => expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: RECOVERED_DOCUMENT }));
});

it('keeps an unknown recovery key, offers manual lookup and never resends', async () => {
  const { storage, values } = memoryStorage({ [CHAT_SEND_OPERATION_KEY_NAME]: 'k'.repeat(43) });
  const { calls, port } = frozenPort(async (params) => acceptedSend(params));
  const api = createChatSendApi(port, { storage });
  render(<Harness capabilities={buildCapabilities({ chatSend: api })} route={{ conversationId: DOCUMENT }} />);
  expect(await screen.findByText('无法确认该操作是否已持久接受；不会自动重发。')).toBeInTheDocument();
  expect(calls).toHaveLength(1);
  expect(values.get(CHAT_SEND_OPERATION_KEY_NAME)).toBe('k'.repeat(43));
  fireEvent.click(screen.getByRole('button', { name: '查询原消息结果' }));
  await waitFor(() => expect(calls).toHaveLength(2));
  expect(calls.every(call => call.method === 'message.send.key_lookup')).toBe(true);
  expect(values.get(CHAT_SEND_OPERATION_KEY_NAME)).toBe('k'.repeat(43));
});

it('clears the previous identity key before a remounted chat can look it up', async () => {
  const { storage, values } = memoryStorage({ [CHAT_SEND_OPERATION_KEY_NAME]: 'k'.repeat(43) });
  const old = frozenPort(async (params) => acceptedSend(params));
  const next = frozenPort(async (params) => acceptedSend(params));
  const oldCapabilities = buildCapabilities({ chatSend: createChatSendApi(old.port, { storage }) });
  const newCapabilities = buildCapabilities({ actor: 'user:other', chatSend: createChatSendApi(next.port, { storage }) });
  const original = render(<Harness capabilities={oldCapabilities} route={{ conversationId: DOCUMENT }} />);
  await screen.findByRole('button', { name: '查询原消息结果' });
  original.unmount();

  render(<Harness capabilities={newCapabilities} route={{ conversationId: DOCUMENT }} />);
  await screen.findByRole('textbox', { name: '发消息' });
  expect(values.has(CHAT_SEND_OPERATION_KEY_NAME)).toBe(false);
  expect(next.calls).toEqual([]);
  expect(screen.queryByRole('button', { name: '查询原消息结果' })).not.toBeInTheDocument();
});

function deferredResponse() {
  let resolve!: (value: unknown) => void;
  const promise = new Promise<unknown>(complete => { resolve = complete; });
  return { promise, resolve };
}

it.each(['lookup', 'send'] as const)('fences a previous identity %s receipt from the new tab operation', async (kind) => {
  const key = 'A'.repeat(43);
  const { storage, values } = memoryStorage(kind === 'lookup' ? { [CHAT_SEND_OPERATION_KEY_NAME]: key } : {});
  const delayed = deferredResponse();
  const old = frozenPort(() => delayed.promise, () => delayed.promise);
  const next = frozenPort(async () => { throw new Error('connection lost after dispatch'); });
  const randomBytes = () => new Uint8Array(32);
  const oldCapabilities = buildCapabilities({ chatSend: createChatSendApi(old.port, { storage, randomBytes }) });
  const newCapabilities = buildCapabilities({ actor: 'user:other', chatSend: createChatSendApi(next.port, { storage, randomBytes }) });
  const navigate = vi.fn();
  const view = render(<Harness capabilities={oldCapabilities} route={{ conversationId: DOCUMENT }} navigate={navigate} />);
  if (kind === 'send') await typeAndSend('previous identity message');
  await waitFor(() => expect(old.calls).toHaveLength(1));

  view.rerender(<Harness capabilities={newCapabilities} route={{ conversationId: DOCUMENT }} navigate={navigate} />);
  await typeAndSend('new identity message');
  await waitFor(() => expect(next.calls.map(call => call.method)).toEqual(['message.send']));
  expect(values.get(CHAT_SEND_OPERATION_KEY_NAME)).toBe(key);
  navigate.mockClear();
  await act(async () => {
    delayed.resolve(kind === 'lookup'
      ? { status: 'accepted', commandId: key, conversationId: RECOVERED_CONVERSATION, messageId: 'previous-message' }
      : acceptedSend(old.calls[0].params as ChatSendParams));
  });
  expect(navigate).not.toHaveBeenCalled();
  expect(values.get(CHAT_SEND_OPERATION_KEY_NAME)).toBe(key);
  expect(screen.queryByText('previous identity message')).not.toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: '发消息' })).toHaveValue('new identity message');
});

it('refuses a legacy owner target without dispatching', async () => {
  const { storage, values } = memoryStorage();
  const { calls, port } = frozenPort(async (params) => acceptedSend(params));
  const api = createChatSendApi(port, { storage, randomBytes: () => new Uint8Array(32).fill(4) });
  const caps = buildCapabilities({ chatSend: api, targetUri: 'user:owner', conversations: [] });
  render(<Harness capabilities={caps} route={{ targetUri: 'user:owner' }} />);
  await waitFor(() => expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull());
  const outcome = await api.send({ to: ['user:owner'], message: 'hello', conversationId: CONVERSATION });
  expect(outcome).toEqual({
    status: 'not-started',
    reason: 'target-not-canonical',
    notice: '请选择一位成员或一个 Agent，本次未发送。',
  });
  expect(calls).toHaveLength(0);
  expect(values.size).toBe(0);
});

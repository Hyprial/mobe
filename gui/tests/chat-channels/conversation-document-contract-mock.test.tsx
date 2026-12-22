/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Contract Mock integration for conversation documents on the one `ChatView` driven by `useChatController` and
 *   `ConnectedRecents`: every answer comes from published daemon-request examples through the Contract Mock engine,
 *   the product transport and its generated client.
 * - Verifies reading the default conversation document, switching to a second document through the object's tabs, sending through
 *   the echoed idempotency key, preserving `bodyOmitted` reasons, and adopting the daemon-assigned default
 *   conversation id on a first send without `conversationId`.
 * - (layer H) The same examples also drive a fake daemon transport behind the generated client. Both entries
 *   must produce the same DOM structure and accessible chat controls.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { useState } from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll } from 'vitest';
import { connectBrowserBackend } from '../../src/app/backend';
import { createConnectedGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { createGeneratedClient } from '../../src/client/generated';
import { connectContractMock } from '../../src/dev/contract-mock';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import { ConnectedChatController, createMessageReadApiFromClient } from '../../src/features/chat-channels';
import type { ChatRoute } from '../../src/state/routes';
import {
  MOCK_ORIGIN, createContractMock, createContractMockFetch, projectContract, withDigest,
  type PresetDocument,
} from '../../contract-mock/index.ts';

const WORKER = 'agent:alice:node:worker';
const DEFAULT_DOCUMENT = 'c.defaultconversationaaaaaaa';
const DEFAULT_CONVERSATION = 'dc.example-default-conversation';
const CONVERSATION_ONE_DOCUMENT = 'c.conversationoneaaaaaaaaaaa';

const CONTRACT = resolve(dirname(fileURLToPath(import.meta.url)), '../../../contract/daemon-request');
const contractFile = (name: string) => JSON.parse(readFileSync(resolve(CONTRACT, name), 'utf8'));

beforeAll(() => {
  window.Element.prototype.hasPointerCapture ??= () => false;
  window.Element.prototype.releasePointerCapture ??= () => {};
  window.HTMLElement.prototype.scrollIntoView ??= () => {};
});

afterEach(() => { sessionStorage.clear(); });

function PreviewHarness({ capabilities }: { readonly capabilities: GuiCapabilities }) {
  const [route, setRoute] = useState<Pick<ChatRoute, 'conversationId' | 'targetUri'>>({});
  const chat = useChatController({
    capabilities,
    route,
    navigate: next => {
      if (next.page === 'chat') setRoute({ conversationId: next.conversationId, targetUri: next.targetUri });
    },
  });
  return <>
    <ConnectedRecents
      capabilities={capabilities}
      selectedId={route.conversationId ?? null}
      onOpen={conversationId => setRoute({ conversationId })}
    />
    <ChatView {...chat} />
  </>;
}

it('the preview shows the worker conversation from conversations.history and switches documents', async () => {
  const user = userEvent.setup();
  const bootstrap = await connectContractMock({ scenario: 'success' });
  const capabilities = createConnectedGuiCapabilities(bootstrap.connection);
  const { container } = render(<PreviewHarness capabilities={capabilities} />);

  const defaultRow = await waitFor(() => {
    const button = container.querySelector<HTMLButtonElement>(`[data-conversation-id="${DEFAULT_DOCUMENT}"] button`);
    expect(button).not.toBeNull();
    return button!;
  });
  await user.click(defaultRow);
  const list = await screen.findByRole('list', { name: '消息' });
  expect(await within(list).findByText('hello')).toBeVisible();

  const tabs = screen.getByRole('tablist', { name: /worker 的对话/ });
  const secondTab = tabs.querySelector<HTMLButtonElement>(`[data-tab-id="${CONVERSATION_ONE_DOCUMENT}"]`);
  expect(secondTab).not.toBeNull();
  await user.click(secondTab!);
  const secondList = await screen.findByRole('list', { name: '消息' });
  expect(await within(secondList).findByText('演示消息，请确认收到。')).toBeVisible();
  expect(within(secondList).queryByText('hello')).not.toBeInTheDocument();

  const composer = await screen.findByRole('textbox', { name: '发消息' });
  const reception = vi.spyOn(capabilities.groupAdmin!, 'reception');
  await user.type(composer, 'browser hello');
  await user.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(composer).toHaveValue(''));
  expect(within(secondList).getByText('演示消息，请确认收到。')).toBeVisible();
  expect(secondList.querySelectorAll('[data-message-id="message-1"]')).toHaveLength(1);
  expect(reception).not.toHaveBeenCalled();
  expect(screen.queryByText(/发送结果未知/)).not.toBeInTheDocument();
});

it('renders the same chat DOM and controls through the preview and daemon client entries', async () => {
  const { connection } = await connectContractMock({ scenario: 'success' });
  const table = withDigest(projectContract(contractFile('openapi.json'), contractFile('http-envelope.schema.json')));
  const daemon = createContractMock(table, { scenario: 'success' });
  const daemonClient = createGeneratedClient({
    async invoke<T>(method: string, params: unknown): Promise<T> {
      const { payload } = daemon.handle(method, params);
      if (payload.ok !== true) throw new Error(`Unexpected refusal for ${method}`);
      return payload.result as T;
    },
  });

  async function structure(capabilities: GuiCapabilities) {
    const view = render(<PreviewHarness capabilities={capabilities} />);
    try {
      const defaultRow = await waitFor(() => {
        const button = view.container.querySelector<HTMLButtonElement>(`[data-conversation-id="${DEFAULT_DOCUMENT}"] button`);
        expect(button).not.toBeNull();
        return button!;
      });
      await userEvent.click(defaultRow);
      const stream = await screen.findByRole('list', { name: '消息' });
      expect(await within(stream).findByText('hello')).toBeVisible();
      await userEvent.type(await screen.findByRole('textbox', { name: '发消息' }), 'parity draft');
      expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
      const chat = view.container.querySelector('[data-page="chat"]')!;
      return [...chat.querySelectorAll('*')].map(node => [
        node.tagName, node.getAttribute('class'), node.getAttribute('role'), node.getAttribute('aria-label'),
        node.getAttribute('type'), node.hasAttribute('disabled'),
      ]);
    } finally {
      view.unmount();
    }
  }

  const preview = await structure(createConnectedGuiCapabilities(connection));
  const product = await structure(createConnectedGuiCapabilities({ ...connection, client: daemonClient }));
  expect(product).toEqual(preview);
});

it('reads the body-omitted example and keeps its reason', async () => {
  const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'conversations.history': 'body-omitted' } });
  const api = createMessageReadApiFromClient(bootstrap.connection.client);
  const page = await api.history(CONVERSATION_ONE_DOCUMENT);
  expect(page.entries.map(entry => [entry.messageId, entry.message, entry.bodyOmitted])).toEqual([
    ['message-1', '演示消息，请确认收到。', undefined],
    ['message-2', '', 'redacted'],
  ]);
});

it('a first send names no conversation and the answered id resolves to the default document', async () => {
  const presets: PresetDocument = {
    version: 1,
    presets: {
      'first-send': {
        scenario: 'success', methodScenarios: { 'conversations.list': 'empty', 'message.query': 'empty' },
        cases: { 'message.send': 'accepted-send-without-conversation-id' },
      },
      success: { scenario: 'success' },
    },
    transitions: [{ preset: 'first-send', method: 'message.send', next: 'success' }],
    inputGuards: [],
  };
  const table = withDigest(projectContract(contractFile('openapi.json'), contractFile('http-envelope.schema.json')));
  const mock = createContractMock(table, { preset: 'first-send' }, { presets });
  const replies: Array<{ method: string; params: unknown; result: unknown }> = [];
  const handle = mock.handle;
  mock.handle = (method, params) => {
    const reply = handle(method, params);
    replies.push({ method, params, result: reply.payload.result });
    return reply;
  };
  const memory = new Map<string, string>();
  const bootstrap = await connectBrowserBackend({
    fetch: createContractMockFetch(mock, { principal: { owner: 'alice', node: 'node', actor: 'user:alice' } }),
    storage: {
      getItem: key => memory.get(key) ?? null,
      setItem: (key, value) => { memory.set(key, value); },
      removeItem: key => { memory.delete(key); },
    },
    location: { origin: MOCK_ORIGIN, hash: '#grant=contract-mock-launch', pathname: '/', search: '' },
    history: { replaceState() {} },
  });
  const capabilities = createConnectedGuiCapabilities(bootstrap.connection);
  const read = capabilities.messageRead!;
  const controller = new ConnectedChatController({
    targets: capabilities.chatTargets!,
    query: view => read.query(view),
    conversations: cursor => read.conversations(cursor),
    history: (documentId, cursor, mode) => read.history(documentId, cursor, mode),
    send: capabilities.chatSend,
    identity: capabilities.chatSession?.actor,
  });

  await controller.start();
  expect(controller.getSnapshot().sessions).toEqual([]);
  controller.select(WORKER);
  expect(controller.getSnapshot().entries[WORKER].conversationId).toBeNull();
  await controller.send(WORKER, 'hello');

  const sends = replies.filter(reply => reply.method === 'message.send');
  expect(sends).toHaveLength(1);
  expect(sends[0].params).not.toHaveProperty('conversationId');
  const answered = sends[0].result as { conversationId: string; messageId: string; deliveries: Array<{ conversationId: string }> };
  expect(answered.conversationId).toBe(DEFAULT_CONVERSATION);
  expect(answered.deliveries.map(delivery => delivery.conversationId)).toEqual([DEFAULT_CONVERSATION]);
  expect(controller.getSnapshot().entries[WORKER].operation?.status).toBe('success');
  expect(controller.getSnapshot().entries[WORKER].conversationId).toBe(DEFAULT_CONVERSATION);
  await waitFor(() => {
    const entry = controller.getSnapshot().entries[WORKER];
    expect(entry.documentId).toBe(DEFAULT_DOCUMENT);
    expect(entry.historyStatus).toBe('ready');
  });

  const directory = await read.conversations();
  const head = directory.entries.find(row => row.peer === WORKER && row.conversationId === answered.conversationId);
  expect(head?.documentId).toBe(DEFAULT_DOCUMENT);
  const page = await read.history(DEFAULT_DOCUMENT, undefined, 'tail');
  expect(page.entries.map(entry => [entry.messageId, entry.conversationId, entry.from, entry.message]))
    .toEqual([[answered.messageId, DEFAULT_CONVERSATION, 'user:alice', 'hello']]);
  expect(replies.some(reply => reply.method === 'message.history')).toBe(false);
});

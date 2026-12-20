/**
 * #1487 (t1rd ruling, 2026-12-20): a conversation the user has is never hidden. With a target directory, a direct head
 * whose peer the connection cannot address (an agent no longer listed, a person the phone cannot message) stays in
 * recents and opens read-only: its history loads, there is no composer, and one line says why. A listed agent stays
 * sendable. jsdom evidence with hand-written ports only.
 */
import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import type { ChatSendApi, MessageReadApi } from '../../src/features/chat-channels';
import type { HostLinkPort } from '../../src/features/settings';
import type { GuiRoute } from '../../src/state/routes';

const WORKER = 'agent:owner:node:worker';
const GONE = 'agent:owner:node:gone';
const BOB = 'user:u.ou_' + 'b'.repeat(32);

const send: ChatSendApi = {
  storageName: 'test',
  pendingOperationKey: () => null,
  send: async () => ({ status: 'not-started', reason: 'capability-unavailable', notice: 'test' }),
  recover: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
  sendWithKey: async () => ({ status: 'not-started', reason: 'capability-unavailable', notice: 'test' }),
  recoverKey: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
  clear: () => undefined,
};

const read: MessageReadApi = {
  query: async () => [],
  history: async (documentId) => ({
    entries: [{ kind: 'message' as const, messageId: `m-${documentId}`, conversationId: documentId,
      from: documentId === 'c.bob' ? BOB : GONE, to: 'user:owner', intent: 'request' as const,
      createdAtMs: 1000, message: `history of ${documentId}`, origin: {} }],
    nextCursor: null, pageCompleteness: 'complete',
  }),
  lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  conversations: async () => ({
    entries: [
      { documentId: 'c.worker', conversationId: 'dc.worker', peer: WORKER, lastMessageAtMs: 3 },
      { documentId: 'c.gone', conversationId: 'dc.gone', peer: GONE, lastMessageAtMs: 2 },
      { documentId: 'c.bob', conversationId: 'dc.bob', peer: BOB, lastMessageAtMs: 1 },
    ],
    groups: [], nextCursor: null, recordAvailable: true,
  }),
};

const hostLink: HostLinkPort = {
  subscribe: () => () => {}, getSnapshot: () => null, switchTo: () => {}, addComputer: () => {}, disconnect: () => {},
};

function capabilities(phone: boolean): GuiCapabilities {
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatSend: send,
    chatTargets: async (kind) => kind === 'agent'
      ? [{ targetKind: 'agent', targetUri: WORKER, deliverable: true, actor: WORKER, displayName: 'worker-name' }]
      : [],
    chatSession: { actor: 'user:owner', generation: phone ? 'phone' : 'desktop' },
    ...(phone ? { hostLink } : {}),
  };
}

function ChatShell({ caps }: { readonly caps: GuiCapabilities }) {
  const [conversationId, setConversationId] = useState<string | null>(null);
  const navigate = (route: GuiRoute) => { if (route.page === 'chat') setConversationId(route.conversationId ?? null); };
  const chat = useChatController({ capabilities: caps, route: conversationId ? { conversationId } : {}, navigate });
  return <>
    <ConnectedRecents capabilities={caps} ports={{ avatar: {} }} selectedId={conversationId} onOpen={setConversationId} />
    <ChatView {...chat} />
  </>;
}

async function open(name: RegExp) {
  const nav = await screen.findByRole('navigation', { name: '最近对话' });
  fireEvent.click(await within(nav).findByRole('button', { name }));
}

describe('direct heads the connection cannot address (#1487)', () => {
  it('keeps a removed agent listed and read-only on the desktop', async () => {
    render(<ChatShell caps={capabilities(false)} />);
    await open(new RegExp(GONE));
    expect(await screen.findByText('history of c.gone')).toBeVisible();
    expect(screen.getByText('这个 Agent 已不在目录中，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('keeps a person DM listed and read-only on the phone', async () => {
    render(<ChatShell caps={capabilities(true)} />);
    await open(new RegExp(BOB));
    expect(await screen.findByText('history of c.bob')).toBeVisible();
    expect(screen.getByText('不能从手机给联系人发消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
  });

  it('keeps a listed agent sendable under its display name', async () => {
    render(<ChatShell caps={capabilities(true)} />);
    await open(/worker-name/);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    expect(box).toHaveAttribute('placeholder', '给 worker-name 发消息');
    await waitFor(() => expect(screen.queryByText(/只能查看/)).toBeNull());
  });
});

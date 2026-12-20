/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Rewrites the surviving behaviors of the deleted `ConnectedChatSendPicker` tests onto `ConnectedRecents`,
 *   `useChatController`, and `ChatView`:
 *   1. Requiring explicit conversation selection before sending through `capabilities.chatSend`.
 *   2. Showing empty recents and landing without a composer when the directory is empty.
 *   3. Disabling send (read-only view) when the trusted `chatSession` is absent.
 *   4. Invalidating prior controller draft and selection when the host generation changes.
 *   5. Dropping a late target response from a previous host session after session change.
 * - Clears the previous send adapter on a trusted actor or generation change.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import type { ChatSendApi, MessageReadApi } from '../../src/features/chat-channels';
import type { GuiRoute } from '../../src/state/routes';

const targetUri = 'agent:owner:node:worker';
const DOC_ID = 'c.c1';

function makeSend(intents: unknown[] = []): ChatSendApi {
  return {
    storageName: 'test',
    pendingOperationKey: () => null,
    send: async (intent) => {
      intents.push(intent);
      return { status: 'not-started', reason: 'capability-unavailable', notice: 'test' };
    },
    recover: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
    sendWithKey: async () => ({ status: 'not-started', reason: 'capability-unavailable', notice: 'test' }),
    recoverKey: async () => ({ status: 'idle', notice: '没有可恢复的发送操作键。' }),
    clear: () => undefined,
  };
}

function makeRead(overrides: Partial<MessageReadApi> = {}): MessageReadApi {
  return {
    query: async (view) => (view === 'outbox' ? [{ messageId: 'm1', conversationId: 'c1', sender: 'user:owner', recipient: targetUri }] : []),
    history: async () => ({ entries: [], nextCursor: null, pageCompleteness: 'complete' }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    conversations: async () => ({
      entries: [{ documentId: DOC_ID, conversationId: 'c1', peer: targetUri, lastMessageAtMs: 1 }],
      groups: [],
      nextCursor: null,
      recordAvailable: true,
    }),
    ...overrides,
  };
}

function ChatShell({
  capabilities,
  initialConversationId = null,
}: {
  readonly capabilities: GuiCapabilities;
  readonly initialConversationId?: string | null;
}) {
  const [conversationId, setConversationId] = useState<string | null>(initialConversationId);
  const navigate = (route: GuiRoute) => {
    if (route.page === 'chat') setConversationId(route.conversationId ?? null);
  };
  const chat = useChatController({
    capabilities,
    route: conversationId ? { conversationId } : {},
    navigate,
  });
  return (
    <>
      <ConnectedRecents
        capabilities={capabilities}
        ports={{ avatar: {} }}
        selectedId={conversationId}
        onOpen={(id) => setConversationId(id)}
      />
      <ChatView {...chat} />
    </>
  );
}

describe('ChatView connected send session and directory guards', () => {
  it('requires explicit conversation selection before sending and sends through capabilities.chatSend', async () => {
    const intents: unknown[] = [];
    const queries: string[] = [];
    const baseRead = makeRead();
    const scopedRead = makeRead({
      query: async (view) => {
        queries.push(view);
        return baseRead.query(view);
      },
    });
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: scopedRead,
      chatSend: makeSend(intents),
      chatTargets: async () => [{ targetKind: 'agent', targetUri, deliverable: true, actor: targetUri, displayName: 'Alfred' }],
      chatSession: { actor: 'user:owner', generation: 'host-one' },
    };

    render(<ChatShell capabilities={capabilities} />);

    expect(await screen.findByText('选择一个对话')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    const choice = within(nav).getByRole('button', { name: /Alfred/ });
    await waitFor(() => expect(queries.sort()).toEqual(['inbox', 'outbox']));

    fireEvent.click(choice);
    expect(await screen.findByText('还没有消息')).toBeVisible();
    const box = screen.getByRole('textbox', { name: '发消息' });
    expect(box).toHaveAttribute('placeholder', '给 Alfred 发消息');
    fireEvent.change(box, { target: { value: 'hello' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));

    await waitFor(() => expect(intents).toEqual([{ to: [targetUri], conversationId: 'c1', message: 'hello' }]));
    expect(await screen.findByText('发送失败：test')).toBeVisible();
  });

  it('does not expose a selection or composer when the directory is empty', async () => {
    const intents: unknown[] = [];
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead({
        query: async () => [],
        conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
      }),
      chatSend: makeSend(intents),
      chatTargets: async () => [],
      chatSession: { actor: 'user:owner', generation: 'one' },
    };

    render(<ChatShell capabilities={capabilities} />);
    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(screen.getByText('选择一个对话')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    expect(intents).toEqual([]);
  });

  it('does not enable send when the trusted host session is absent', async () => {
    const capabilities: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead(),
      chatSend: makeSend(),
      chatTargets: async () => [{ targetKind: 'agent', targetUri, deliverable: true, actor: targetUri, displayName: 'worker' }],
    };

    render(<ChatShell capabilities={capabilities} />);
    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    fireEvent.click(within(nav).getByRole('button', { name: /worker/ }));

    expect(await screen.findByText('当前连接不能发消息，只能查看。')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
  });

  it('invalidates prior controller draft and selection state when the host generation changes', async () => {
    const first: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead(),
      chatSend: makeSend(),
      chatTargets: async () => [{ targetKind: 'agent', targetUri, deliverable: true, actor: targetUri, displayName: 'worker' }],
      chatSession: { actor: 'user:owner', generation: 'one' },
    };
    const second: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead({
        query: async () => [],
        conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
      }),
      chatSend: makeSend(),
      chatTargets: async () => [],
      chatSession: { actor: 'user:owner', generation: 'two' },
    };

    const view = render(<ChatShell capabilities={first} initialConversationId={DOC_ID} />);
    const box = await screen.findByRole('textbox', { name: '发消息' });
    fireEvent.change(box, { target: { value: 'draft from gen one' } });
    expect(box).toHaveValue('draft from gen one');

    view.rerender(<ChatShell capabilities={second} initialConversationId={DOC_ID} />);
    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue('draft from gen one')).not.toBeInTheDocument();
  });

  it.each([
    { actor: 'user:owner', generation: 'two' },
    { actor: 'user:other', generation: 'one' },
  ])('clears the previous adapter when the session changes to $actor at generation $generation', async (chatSession) => {
    const clear = vi.fn();
    const previous: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead({
        query: async () => [],
        conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
      }),
      chatTargets: async () => [],
      chatSend: { ...makeSend(), clear },
      chatSession: { actor: 'user:owner', generation: 'one' },
    };
    const view = render(<ChatShell capabilities={previous} />);
    await screen.findByText('还没有对话');
    expect(clear).not.toHaveBeenCalled();

    view.rerender(<ChatShell capabilities={{ ...previous, chatSend: makeSend(), chatSession }} />);
    await waitFor(() => expect(clear).toHaveBeenCalledExactlyOnceWith('identity-change'));
  });

  it('drops an old target response when the host session changes', async () => {
    let finishOld!: (value: readonly { targetKind: string; targetUri: string; deliverable: boolean; actor: string | null }[]) => void;
    const oldTargets = () => new Promise<readonly { targetKind: string; targetUri: string; deliverable: boolean; actor: string | null }[]>(
      (resolve) => { finishOld = resolve; },
    );
    const first: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead(),
      chatSend: makeSend(),
      chatTargets: oldTargets,
      chatSession: { actor: 'user:owner', generation: 'one' },
    };
    const second: GuiCapabilities = {
      ...createWebGuiCapabilities(),
      messageRead: makeRead({
        query: async () => [],
        conversations: async () => ({ entries: [], groups: [], nextCursor: null, recordAvailable: true }),
      }),
      chatSend: makeSend(),
      chatTargets: async () => [],
      chatSession: { actor: 'user:other', generation: 'two' },
    };

    const view = render(<ChatShell capabilities={first} />);
    await waitFor(() => expect(finishOld).toBeDefined());

    view.rerender(<ChatShell capabilities={second} />);
    finishOld([{ targetKind: 'agent', targetUri, deliverable: true, actor: targetUri }]);

    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(screen.queryByRole('button', { name: /worker/ })).not.toBeInTheDocument();
  });
});

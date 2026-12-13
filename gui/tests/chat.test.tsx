/*
 * Decision record (GUI rework F, 2026-12-09): the chat page is the default route, so a case that needs no other
 * page does not navigate.
 * Decision record (GUI rework P1 layer G, 2026-12-09): the fixture chat page that rendered reducer targets and threads
 * is deleted; the chat page reads only the capabilities through the one chat view. A seeded fixture state therefore
 * yields no fixture chat: without a read port the page says it cannot read and offers no composer. The per-target
 * draft now lives in the chat controller and is kept per conversation across route changes. The local-group,
 * explicit-open directory, information-panel toggle and needs-connection note cases went with the fixture page
 * (the object panel is the shell's, asserted in tests/app/shell-contract.test.tsx; the read-only note is asserted in
 * tests/features/chat/route-bridge.test.tsx). jsdom evidence only: it does not prove a real daemon or browser.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { App } from '../src/App';
import { createWebGuiCapabilities, type GuiCapabilities } from '../src/app/capabilities';
import { ChatView, useChatController } from '../src/features/chat';
import { createChatSendApi, type MessageReadApi } from '../src/features/chat-channels';
import type { GuiRoute } from '../src/state/routes';
import { demoFixtureState, AUTHENTICATED_TEST_CAPABILITIES } from './support/demo-baseline';

const OWNER = 'user:owner';
const ALPHA = 'agent:owner:node:alpha';
const BETA = 'agent:owner:node:beta';
const DOC_A = 'c.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const DOC_B = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';

function capabilities(): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({ entries: [
      { documentId: DOC_A, conversationId: 'dc.aaaaaaaaaaaaaaaaaaaaaaaaaa', peer: ALPHA, lastMessageAtMs: 2000 },
      { documentId: DOC_B, conversationId: 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb', peer: BETA, lastMessageAtMs: 1000 },
    ], nextCursor: null, recordAvailable: true }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  const send = createChatSendApi({
    send: async () => { throw new Error('not used'); },
    keyLookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  }, { storage: { getItem: () => null, setItem: () => {}, removeItem: () => {} }, randomBytes: () => new Uint8Array(32) });
  const row = (uri: string, name: string) => ({ targetKind: 'agent', targetUri: uri, actor: uri, deliverable: true,
    displayName: name, status: 'online' });
  return { ...createWebGuiCapabilities(), messageRead: read, chatSend: send,
    chatTargets: async () => [row(ALPHA, 'Alpha'), row(BETA, 'Beta')], chatSession: { actor: OWNER, generation: 'one' } };
}

function Page({ caps, route }: { readonly caps: GuiCapabilities; readonly route: { readonly conversationId: string } }) {
  const navigate = (_route: GuiRoute) => undefined;
  return <ChatView {...useChatController({ capabilities: caps, route, navigate })} />;
}

describe('chat page', () => {
  it('renders no fixture chat from a seeded state: without a read port it says so and offers no composer', async () => {
    render(<App capabilities={AUTHENTICATED_TEST_CAPABILITIES} initialState={demoFixtureState()} />);
    expect(await screen.findByText('当前连接不能读取对话。')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull();
    expect(screen.queryByRole('textbox', { name: '给 Squire 的消息' })).toBeNull();
  });

  it('keeps each conversation draft when the route switches conversations', async () => {
    const caps = capabilities();
    const view = render(<Page caps={caps} route={{ conversationId: DOC_A }} />);
    fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: '给 Alpha 的草稿' } });
    view.rerender(<Page caps={caps} route={{ conversationId: DOC_B }} />);
    await screen.findByRole('heading', { name: /Beta/ });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toHaveValue('');
    view.rerender(<Page caps={caps} route={{ conversationId: DOC_A }} />);
    await screen.findByRole('heading', { name: /Alpha/ });
    expect(await screen.findByRole('textbox', { name: '发消息' })).toHaveValue('给 Alpha 的草稿');
  });
});

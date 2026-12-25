/**
 * A direct message refused because the organization roster is updating: the text stays in the
 * input, the page says to try again later, and a second click sends the same text.
 * Hand-written ports in jsdom; neither a real daemon nor a browser.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { DomainError } from '../../src/client';
import { ChatView, useChatController } from '../../src/features/chat';
import { createChatSendApi, type ChatSendParams } from '../../src/features/chat-channels';

const LOCAL = 'user:u.00000000-0000-4000-8000-000000000001';
const MEMBER = 'user:u.ou_aaaaaaaaaaaaaaaa';
const AGENT = 'agent:owner:node:worker';
const ORG = 'group-one';
const NOTICE = '组织成员信息正在更新，请稍后重试。本次未发送。';
const TEXT = '第一行\n第二行，还没发出去';

function rosterUpdating(target: string) {
  return new DomainError('TARGET_UNRESOLVED', 'refused', { target, reason: 'roster-updating' }, {
    method: 'message.send', requestId: 'request-1', status: 409, dispatch: 'dispatched',
    catalogDigest: null, attempts: 1, startedAt: Date.now(), durationMs: 2,
  });
}

function setup() {
  const row = (targetKind: string, uri: string, status: string, orgs: string[]) => (
    { targetKind, actor: uri, targetUri: uri, displayName: 'Member', status, deliverable: true, orgs });
  const chatTargets = async (kind: string) => kind === 'agent'
    ? [row('agent', AGENT, 'online', [ORG])] : [row('user', LOCAL, 'local-inbox', []), row('user', MEMBER, 'unknown', [ORG])];
  const send = vi.fn(async (params: ChatSendParams) => ({
    ok: true, operationId: params.idempotencyKey, messageId: 'mine', conversationId: 'one',
    deliveries: [{ target: params.to[0], messageId: 'mine', conversationId: 'one' }],
  }));
  const caps = {
    ...createWebGuiCapabilities(), chatTargets, chatSession: { actor: LOCAL.slice(5), generation: 'one' },
    messageRead: {
      conversations: async () => ({ participant: LOCAL, entries: [], nextCursor: null }),
      history: async () => ({ entries: [], nextCursor: null }),
      query: async () => [], lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    chatSend: createChatSendApi({ send, keyLookup: async () => null }, { randomBytes: n => new Uint8Array(n) }),
  } as unknown as GuiCapabilities;
  return { caps, send };
}

function Chat({ caps, targetUri }: { caps: GuiCapabilities; targetUri: string }) {
  const chat = useChatController({ capabilities: caps, route: { targetUri, orgId: ORG }, navigate: () => {} });
  return <ChatView {...chat} />;
}

it.each([MEMBER, AGENT])('keeps the typed text and offers a retry while the roster is updating: %s', async target => {
  const { caps, send } = setup();
  send.mockRejectedValueOnce(rosterUpdating(target));
  render(<Chat caps={caps} targetUri={target} />);
  const input = () => screen.getByRole('textbox', { name: '发消息' });
  fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: TEXT } });
  fireEvent.click(screen.getByRole('button', { name: '发送' }));

  expect((await screen.findAllByText(NOTICE, { exact: false })).length).toBeGreaterThan(0);
  expect(send).toHaveBeenCalledTimes(1);
  expect(input()).toHaveValue(TEXT);
  expect(input()).toBeEnabled();
  expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: '发送' }));
  await waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(send.mock.calls[1][0]).toMatchObject({ to: [target], message: TEXT });
  await waitFor(() => expect(input()).toHaveValue(''));
  expect(screen.queryByText(NOTICE, { exact: false })).not.toBeInTheDocument();
});

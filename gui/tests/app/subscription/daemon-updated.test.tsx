// @vitest-environment jsdom
// The conversation list after the daemon was updated (#3009): the real transport, client and list over a fake
// fetch. The remembered state lasts as long as the page, so this file holds one test.
import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { HttpTransport } from '../../../src/client';
import { ConnectedRecents } from '../../../src/features/chat';
import { createMessageReadApi } from '../../../src/features/chat-channels';

const WORKER = `agent:alice:node:a.${'w'.repeat(26)}`;
const DIRECT = `c.${'d'.repeat(26)}`;
const NOTICE = 'mobe 已更新，请退出后重新打开。数据不受影响。';
const PASSING = '对话目录暂时读不到。';

const refused = (reason: string) => ({
  status: 503,
  body: {
    schemaVersion: 1, ok: false, requestId: 'req', code: 'CATALOG_STALE', message: 'stale',
    dispatch: 'not-dispatched', method: 'conversations.list', data: { reason },
  },
});
const listed = {
  status: 200,
  body: {
    schemaVersion: 1, ok: true, requestId: 'req', dispatch: 'dispatched', method: 'conversations.list',
    result: {
      ok: true, participant: 'user:alice', nextCursor: null, recordAvailable: true,
      conversations: [{
        conversationId: DIRECT, legacyConversationId: 'direct-1', peer: WORKER, lastMessageAtMs: 3_000,
        lastMessageId: 'm', messages: 1,
      }],
    },
  },
};

it('says that mobe was updated once a request is refused for it, and keeps saying it', async () => {
  let answer: { status: number; body: object } = refused('EPOCH_INCONSISTENT');
  const transport = new HttpTransport({
    baseUrl: 'http://127.0.0.1:47831/', token: 'test-token-not-a-secret', requestBudgetMs: 1000,
    fetch: (async () => new Response(JSON.stringify(answer.body), {
      status: answer.status, headers: { 'content-type': 'application/json' },
    })) as typeof fetch,
  });
  const read = createMessageReadApi({
    request: async (method, params) => (await transport.invoke(method, params)).result,
  });
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    chatTargets: async () => [{
      targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true,
      agentId: WORKER.split(':').at(-1)!, displayName: 'worker', status: 'online',
    }],
    messageRead: { ...read, query: async () => [] },
    groupChatRead: { history: async () => ({ entries: [], nextCursor: null }) },
    chatSession: { actor: 'user:alice', generation: 'g-1' },
  };
  render(<ConnectedRecents capabilities={capabilities} ports={{ avatar: {} }} selectedId={null} onOpen={() => {}} />);

  expect(await screen.findByText(PASSING)).toBeVisible();
  expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();

  answer = refused('DAEMON_UPDATED');
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText(NOTICE)).toBeVisible();
  expect(screen.queryByText(PASSING)).not.toBeInTheDocument();

  answer = listed;
  fireEvent.click(await screen.findByRole('button', { name: '重试' }));
  const nav = await screen.findByRole('navigation', { name: '最近对话' });
  expect(await within(nav).findByRole('button', { name: /worker/ })).toBeVisible();
  expect(within(nav).getByText(NOTICE)).toBeVisible();
});

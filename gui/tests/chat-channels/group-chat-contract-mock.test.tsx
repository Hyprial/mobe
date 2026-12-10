/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Exercises the published contract examples through the Contract Mock engine, product transport, generated
 *   client, `createConnectedGuiCapabilities`, `ConnectedRecents`, `useChatController`, and `ChatView` without
 *   any hand-written responses.
 * - Empirically verifies every row of the Plan §4 Contract Mock example-selection table.
 * - jsdom evidence through Contract Mock only; it proves neither a real daemon nor a browser.
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { connectBrowserBackend } from '../../src/app/backend';
import { createConnectedGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { connectContractMock } from '../../src/dev/contract-mock';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import type { GuiRoute } from '../../src/state/routes';
import {
  MOCK_ORIGIN,
  createContractMock,
  createContractMockFetch,
  projectContract,
  withDigest,
} from '../../contract-mock/index.ts';

const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const REVIEWER_ID = 'a.revieweraaaaaaaaaaaaaaaaaa';

const CONTRACT = resolve(dirname(fileURLToPath(import.meta.url)), '../../../contract/daemon-request');
const contractFile = (name: string) => JSON.parse(readFileSync(resolve(CONTRACT, name), 'utf8'));

function ContractChatShell({ capabilities }: { readonly capabilities: GuiCapabilities }) {
  const [conversationId, setConversationId] = useState<string | null>(null);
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

describe('group chat through Contract Mock', () => {
  it('lists the release group from with-groups and renders group-page history on ChatView', async () => {
    const user = userEvent.setup();
    const bootstrap = await connectContractMock({ scenario: 'success' });
    const capabilities = createConnectedGuiCapabilities(bootstrap.connection);
    expect(capabilities.groupChatRead).toBeDefined();

    render(<ContractChatShell capabilities={capabilities} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    const releaseButton = within(nav).getByRole('button', { name: /release/ });
    expect(releaseButton).toBeVisible();

    await user.click(releaseButton);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(await within(list).findByText('alice创建了群聊「release」')).toBeVisible();
    expect(within(list).getByText('alice添加了 worker')).toBeVisible();
    expect(within(list).getByText('alice添加了 reviewer')).toBeVisible();

    const firstMsg = list.querySelector<HTMLLIElement>('[data-message-id="9d8a1d0a-a425-54aa-aa4e-cf4181c07c44"]')!;
    expect(within(firstMsg).getByText('please cut the release')).toBeVisible();
    const secondMsg = list.querySelector<HTMLLIElement>('[data-message-id="177b169b-10bc-5b64-b466-385489614053"]')!;
    expect(within(secondMsg).getByText('please tag the release')).toBeVisible();
    const secondQuote = within(secondMsg).getByRole('button', { name: '查看原消息：alice' });
    expect(within(secondQuote).getByText('please cut the release')).toBeVisible();
    const thirdMsg = list.querySelector<HTMLLIElement>('[data-message-id="e92ae14b-dccb-57c9-ae32-6ec373320caa"]')!;
    expect(within(thirdMsg).getByText('tag is pushed')).toBeVisible();

    const input = screen.getByRole('textbox', { name: '发消息' });
    expect(input).toBeVisible();
    await user.type(input, 'ship preview release');
    await user.click(screen.getByRole('button', { name: '发送' }));
    await waitFor(() => {
      expect(input).toHaveValue('');
    });
    expect(screen.queryByText(/发送结果未知/)).not.toBeInTheDocument();
  });

  it('renders the structured worker mention in the Contract Mock group-page example', async () => {
    const user = userEvent.setup();
    const bootstrap = await connectContractMock({ scenario: 'success' });
    render(<ContractChatShell capabilities={createConnectedGuiCapabilities(bootstrap.connection)} />);
    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    await user.click(within(nav).getByRole('button', { name: /release/ }));
    const list = await screen.findByRole('list', { name: '消息' });
    const reply = list.querySelector<HTMLLIElement>('[data-message-id="177b169b-10bc-5b64-b466-385489614053"]')!;
    expect(within(reply).getByText('please tag the release')).toBeVisible();
    expect(within(reply).getByText('@worker')).toBeVisible();
  });

  it('verifies every row of the Plan §4 Contract Mock example-selection table', async () => {
    const table = withDigest(projectContract(contractFile('openapi.json'), contractFile('http-envelope.schema.json')));
    const mock = createContractMock(table, { preset: 'success' });
    const memory = new Map<string, string>();
    const bootstrap = await connectBrowserBackend({
      fetch: createContractMockFetch(mock),
      storage: {
        getItem: (key) => memory.get(key) ?? null,
        setItem: (key, value) => { memory.set(key, value); },
        removeItem: (key) => { memory.delete(key); },
      },
      location: { origin: MOCK_ORIGIN, hash: '#grant=contract-mock-launch', pathname: '/', search: '' },
      history: { replaceState() {} },
    });
    const client = bootstrap.connection.client;

    const listed = await client.conversations.list({ kinds: ['direct', 'group'] });
    expect(listed.conversations.some((c) => c.kind === 'group' && c.conversationId === GROUP_ID)).toBe(true);

    const history = await client.conversations.history({ conversationId: GROUP_ID });
    expect(history.entries).toHaveLength(6);
    expect(history.memberNames).toEqual({
      'user:alice': 'alice',
      [WORKER_ID]: 'worker',
      [REVIEWER_ID]: 'reviewer',
    });

    const got = await client.conversations.get({ conversationId: GROUP_ID });
    expect(got.title).toBe('release');
    expect(got.members).toHaveLength(3);

    const added = await client.conversations.members.add({
      conversationId: GROUP_ID,
      member: WORKER_ID,
      idempotencyKey: 'k'.repeat(43),
    });
    expect(added.conversationId).toBe(GROUP_ID);

    const removedReviewer = await client.conversations.members.remove({
      conversationId: GROUP_ID,
      memberId: REVIEWER_ID,
      idempotencyKey: 'r'.repeat(43),
    });
    expect(removedReviewer.conversationId).toBe(GROUP_ID);

    const removedWorker = await client.conversations.members.remove({
      conversationId: GROUP_ID,
      memberId: WORKER_ID,
      idempotencyKey: 'w'.repeat(43),
    });
    expect(removedWorker.conversationId).toBe(GROUP_ID);
    expect(removedWorker.members.map((member) => member.memberId)).toEqual(['user:alice', REVIEWER_ID]);

    const posted = await client.conversations.post({
      conversationId: GROUP_ID,
      message: 'hello',
      summary: 'hello',
      idempotencyKey: 'p'.repeat(43),
    });
    expect(posted.operationId).toBe('p'.repeat(43));

    const created = await client.conversations.create({
      title: 'release',
      members: [WORKER_ID, REVIEWER_ID],
      idempotencyKey: 'c'.repeat(43),
    });
    expect(created.conversationId).toBe(GROUP_ID);
    expect(created.title).toBe('release');
    expect(created.members.map((member) => member.memberId)).toEqual(['user:alice', WORKER_ID, REVIEWER_ID]);

    await expect(client.conversations.create({
      title: 'custom-group',
      members: [WORKER_ID],
      idempotencyKey: 'c'.repeat(43),
    })).rejects.toMatchObject({ code: 'MOCK_EXAMPLE_MISSING' });
  });
});

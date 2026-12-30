/**
 * Decision record (#2241, 2026-12-23):
 * - The object panel names what its buttons act on, so opening another conversation closes it in the same update,
 *   before the new conversation has loaded. These tests use the real shell, reducer and conversations module.
 * - Moves inside the open conversation (an address resolved to its document, a tab of the same Agent) keep it.
 */
import { useReducer } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AppShell } from '../../src/app/AppShell';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../../src/app/capabilities';
import { createRouteRegistry, defineRouteModule } from '../../src/app/routes';
import { conversationsModule } from '../../src/app/routes/conversations';
import type { MessageReadApi } from '../../src/features/chat-channels';
import { appReducer, createEmptyState } from '../../src/state/appReducer';
import type { ChatRoute } from '../../src/state/routes';
import type { AppState } from '../../src/state/types';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../support/demo-baseline';

const OWNER = 'user:alice';
const WORKER_URI = 'agent:alice:node:worker';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const FIRST = `g.${'a'.repeat(26)}`;
const SECOND = `g.${'b'.repeat(26)}`;
const DIRECT_ONE = `c.${'c'.repeat(26)}`;
const DIRECT_TWO = `c.${'d'.repeat(26)}`;

const agentPanel = defineRouteModule({
  id: 'agents',
  pages: {},
  panels: { agent: ({ subject }) => <aside aria-label="Agent 面板">{subject.kind === 'agent' ? subject.agentId : ''}</aside> },
});
const registry = createRouteRegistry([conversationsModule, agentPanel]);

function capabilities(): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [
        { documentId: DIRECT_ONE, conversationId: 'dc.one', peer: WORKER_URI, lastMessageAtMs: 200 },
        { documentId: DIRECT_TWO, conversationId: 'dc.two', peer: WORKER_URI, lastMessageAtMs: 100 },
      ],
      groups: [
        { conversationId: FIRST, title: '群甲', memberCount: 2, lastMessageAtMs: 5000 },
        { conversationId: SECOND, title: '群乙', memberCount: 2, lastMessageAtMs: 4000 },
      ],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...AUTHENTICATED_TEST_CAPABILITIES,
    chatTargets: async () => [{
      targetKind: 'agent', targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true,
      agentId: WORKER_ID, displayName: 'worker', status: 'online',
    }],
    messageRead: read,
    groupAdmin: {
      createGroup: async () => { throw new Error('unused'); },
      addMember: async () => { throw new Error('unused'); },
      removeMember: async () => { throw new Error('unused'); },
      getGroup: async () => ({
        conversationId: FIRST, title: '群甲', createdBy: OWNER, createdAtMs: 1, self: OWNER, canManageMembers: true,
        members: [{ memberId: OWNER, kind: 'user', displayName: '我', manager: true, joinedAtMs: 1, addedBy: OWNER }],
      }),
    },
    groupChatRead: {
      history: (id) => id === SECOND ? new Promise(() => {}) : Promise.resolve({ entries: [
        { messageId: 'minute-1', message: '会议纪要', from: OWNER, to: FIRST, conversationId: FIRST,
          kind: 'message' as const, intent: 'request' as const, origin: {}, createdAtMs: 1234 },
      ], nextCursor: null }),
    },
    chatSession: { actor: OWNER, generation: 'g-1' },
  };
}

let state: AppState;
const caps = capabilities();

function Harness({ route }: { readonly route: ChatRoute }) {
  const [current, dispatch] = useReducer(appReducer, undefined, () =>
    appReducer(createEmptyState(), { type: 'navigate', ...route }));
  state = current;
  return (
    <GuiCapabilitiesProvider value={caps}>
      <AppShell state={current} dispatch={dispatch} registry={registry} />
    </GuiCapabilitiesProvider>
  );
}

const panel = () => document.querySelector('.app-panel');
const recents = () => screen.findByRole('navigation', { name: '最近对话' });

async function openPanel(route: ChatRoute, title: RegExp) {
  render(<Harness route={route} />);
  await within(await recents()).findByRole('button', { name: /群乙/ });
  const pill = await screen.findByRole('button', { name: '打开对象面板' });
  await waitFor(() => expect(pill).toHaveTextContent(title));
  fireEvent.click(pill);
  await waitFor(() => expect(panel()).not.toBeNull());
}

describe('the object panel and the open conversation', () => {
  it('F13.02 #3443 经群详情两次定位同一行，返回恢复第二次的条件', async () => {
    await openPanel({ page: 'chat', conversationId: FIRST }, /群甲/);
    for (const query of ['会议', '纪要']) {
      if (query === '纪要') fireEvent.click(screen.getByRole('button', { name: '打开对象面板' }));
      fireEvent.click(await screen.findByRole('button', { name: '搜索消息' }));
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: query } });
      const dialog = within(screen.getByRole('dialog', { name: '搜索消息' }));
      fireEvent.click(dialog.getByRole('button', { name: '搜索' }));
      fireEvent.click(await dialog.findByRole('button', { name: /会议纪要/ }));
      await waitFor(() => expect(panel()).toBeNull());
      expect(state.route).toMatchObject({ conversationId: FIRST, focusMessageId: 'minute-1' });
      fireEvent.click(await screen.findByRole('button', { name: '返回搜索' }));
      expect(screen.getByRole('searchbox')).toHaveValue(query);
      const restored = within(screen.getByRole('dialog', { name: '搜索消息' }));
      expect(restored.queryByText(/会议纪要/)).toBeNull();
      fireEvent.keyDown(document, { key: 'Escape' });
      await waitFor(() => expect(screen.queryByRole('searchbox')).toBeNull());
    }
  });

  it('closes the first group panel at once when another group is opened, while that group is still loading', async () => {
    await openPanel({ page: 'chat', conversationId: FIRST }, /群甲/);
    expect(state.shell?.panel).toEqual({ kind: 'group', conversationId: FIRST });

    fireEvent.click(within(await recents()).getByRole('button', { name: /群乙/ }));
    expect(state.route).toEqual({ page: 'chat', conversationId: SECOND });
    expect(panel()).toBeNull();
  });

  it('keeps the panel when the open conversation is selected again', async () => {
    await openPanel({ page: 'chat', conversationId: FIRST }, /群甲/);
    fireEvent.click(within(await recents()).getByRole('button', { name: /群甲/ }));
    expect(panel()).not.toBeNull();
  });

  it('keeps the Agent panel while switching between tabs of the same Agent', async () => {
    await openPanel({ page: 'chat', conversationId: DIRECT_ONE }, /worker/);
    const tab = document.querySelector<HTMLButtonElement>(`[data-tab-id="${DIRECT_TWO}"]`);
    expect(tab).not.toBeNull();
    fireEvent.click(tab!);
    await waitFor(() => expect(state.route).toEqual({ page: 'chat', conversationId: DIRECT_TWO }));
    expect(await screen.findByRole('complementary', { name: 'Agent 面板' })).toHaveTextContent(WORKER_ID);
  });

  it('keeps the panel while the open conversation resolves from an address to its document', () => {
    const opened = appReducer(createEmptyState(), { type: 'navigate', page: 'chat', targetUri: WORKER_URI });
    const withPanel = appReducer(opened, { type: 'shell-panel', subject: { kind: 'agent', agentId: WORKER_ID } });
    const moved = appReducer(withPanel, { type: 'move-chat', route: { page: 'chat', conversationId: DIRECT_ONE } });
    expect(moved.route).toEqual({ page: 'chat', conversationId: DIRECT_ONE });
    expect(moved.shell).toMatchObject({ panel: { kind: 'agent', agentId: WORKER_ID }, lastChat: moved.route });
  });

  it('closes the panel for every way of opening another conversation, also by way of another page', () => {
    const first = appReducer(createEmptyState(), { type: 'navigate', page: 'chat', conversationId: FIRST });
    const withPanel = appReducer(first, { type: 'shell-panel', subject: { kind: 'group', conversationId: FIRST } });
    const contacts = appReducer(withPanel, { type: 'navigate', page: 'contacts' });
    expect(contacts.shell?.panel).toBeNull();
    expect(appReducer(contacts, { type: 'navigate', page: 'chat', conversationId: FIRST }).shell?.panel).toBeNull();
    expect(appReducer(contacts, { type: 'navigate', page: 'chat', conversationId: SECOND }).shell?.panel).toBeNull();
    expect(appReducer(withPanel, { type: 'navigate', page: 'chat', targetUri: WORKER_URI }).shell?.panel).toBeNull();
    expect(appReducer(withPanel, { type: 'open-agent-chat', targetId: WORKER_URI }).shell?.panel).toBeNull();
    expect(appReducer(withPanel, { type: 'navigate', page: 'chat' }).shell?.panel).toBeNull();
  });

  it('F10.01 closes the Agent panel on leaving chat without losing the last conversation', () => {
    const opened = appReducer(createEmptyState(), { type: 'navigate', page: 'chat', targetUri: WORKER_URI });
    const before = appReducer(opened, { type: 'shell-panel', subject: { kind: 'agent', agentId: WORKER_ID } });
    const after = appReducer(before, { type: 'navigate', page: 'contacts' });
    expect(after.shell).toMatchObject({ panel: null, lastChat: opened.route });
  });

  it('shows the panel a control opens for the conversation it has just opened', () => {
    const first = appReducer(createEmptyState(), { type: 'navigate', page: 'chat', conversationId: FIRST });
    const second = appReducer(first, { type: 'navigate', page: 'chat', conversationId: SECOND });
    const subject = { kind: 'group', conversationId: SECOND, addMembers: true } as const;
    expect(appReducer(second, { type: 'shell-panel', subject }).shell?.panel).toEqual(subject);
  });
});

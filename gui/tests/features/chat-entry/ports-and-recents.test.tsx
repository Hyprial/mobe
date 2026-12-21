/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §2.3, §3.2 R5/R8/R10, §5.1, layer D):
 * - Pins `createConversationPorts` catalog gating (`unread`, `markRead`, `find`), pure recent-row preview/badge
 *   formatting, connected recents with and without the `unread` port, batch avatar loading, and the static
 *   `MobeCard` mark without a session. Main Agent slot behaviour is pinned in `main-agent.test.tsx`; the #1451
 *   contact draft tests moved to `main-agent-contact-drafts.test.tsx`.
 * - jsdom evidence with hand-written ports only; proves neither a real daemon nor Contract Mock runtime.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import type { MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import {
  ConnectedRecents,
  MobeCard,
  createConversationPorts,
  recentAvatarSubject,
  recentRows,
  type ConversationPorts,
  type ConversationUnreadItem,
} from '../../../src/features/chat';
import type { MessageReadApi } from '../../../src/features/chat-channels';

const OWNER = 'user:owner';
const WORKER = 'agent:owner:node:worker';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const SEND_ID = 'dc.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOC_DIRECT = 'c.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const DOC_EMPTY = 'c.eeeeeeeeeeeeeeeeeeeeeeeeee';
const GROUP_ID = 'g.cccccccccccccccccccccccccc';
const NOW = new Date(2026, 11, 9, 20, 55).getTime();

function accessOf(allowed: ReadonlySet<string>): MethodAccess {
  return (method) => (allowed.has(method)
    ? { available: true }
    : { available: false, code: 'METHOD_NOT_FOUND', reason: `${method} absent` });
}

function fakeClient() {
  const calls: Array<{ method: string; params: unknown }> = [];
  const client = {
    avatar: {
      list: async (params: unknown) => {
        calls.push({ method: 'avatar.list', params });
        return { avatars: [] };
      },
    },
    conversations: {
      unread: {
        list: async (params: unknown) => {
          calls.push({ method: 'conversations.unread.list', params });
          return {
            items: [{
              conversationId: DOC_DIRECT,
              unreadCount: 3,
              lastReadMessageId: 'm-1',
              preview: { messageId: 'm-2', fromDisplayName: 'Worker', excerpt: '已整理完毕', bodyOmitted: false },
            }],
          };
        },
      },
      read: {
        mark: async (params: unknown) => {
          calls.push({ method: 'conversations.read.mark', params });
          return { conversationId: DOC_DIRECT, unreadCount: 0, lastReadMessageId: 'm-2' };
        },
      },
      find: async (params: unknown) => {
        calls.push({ method: 'conversations.find', params });
        return { conversationId: DOC_DIRECT };
      },
    },
  } as unknown as GeneratedClient;
  return { client, calls };
}

function directoryCapabilities(): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: [
        { documentId: DOC_DIRECT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: NOW - 60_000 },
        { documentId: DOC_EMPTY, conversationId: 'dc.empty', peer: 'agent:owner:node:helper', lastMessageAtMs: NOW - 180_000 },
      ],
      groups: [
        { conversationId: GROUP_ID, title: '设计评审群', memberCount: 3, lastMessageAtMs: NOW },
      ],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    groupChatRead: { history: async () => ({ entries: [], nextCursor: null }) },
    chatTargets: async () => [
      { targetKind: 'agent', targetUri: WORKER, actor: WORKER, deliverable: true, agentId: WORKER_ID, displayName: 'Worker' },
      { targetKind: 'agent', targetUri: 'agent:owner:node:helper', actor: 'agent:owner:node:helper', deliverable: true, displayName: 'Helper' },
    ],
    chatSession: { actor: OWNER, generation: 'one' },
  };
}

describe('createConversationPorts', () => {
  it('exposes unread, markRead and find only when allowed by methodAccess and present on client', async () => {
    const { client, calls } = fakeClient();
    const denied = createConversationPorts({ client, methodAccess: accessOf(new Set()) });
    expect(denied.unread).toBeUndefined();
    expect(denied.markRead).toBeUndefined();
    expect(denied.find).toBeUndefined();
    expect(denied.avatar.list).toBeUndefined();

    const partial = createConversationPorts({
      client,
      methodAccess: accessOf(new Set(['conversations.unread.list'])),
    });
    expect(partial.unread).toBeTypeOf('function');
    expect(partial.markRead).toBeUndefined();
    expect(partial.find).toBeUndefined();

    const full = createConversationPorts({
      client,
      methodAccess: accessOf(new Set([
        'conversations.unread.list',
        'conversations.read.mark',
        'conversations.find',
      ])),
    });
    const items = await full.unread!([DOC_DIRECT]);
    expect(items).toHaveLength(1);
    expect(items[0].unreadCount).toBe(3);
    expect(await full.markRead!(DOC_DIRECT, 'm-2')).toEqual({
      conversationId: DOC_DIRECT,
      unreadCount: 0,
      lastReadMessageId: 'm-2',
    });
    expect(await full.find!(WORKER)).toBe(DOC_DIRECT);
    expect(calls).toEqual([
      { method: 'conversations.unread.list', params: { conversationIds: [DOC_DIRECT] } },
      { method: 'conversations.read.mark', params: { conversationId: DOC_DIRECT, throughMessageId: 'm-2' } },
      { method: 'conversations.find', params: { target: WORKER } },
    ]);
  });
});

describe('recentRows preview, unread and avatar projection', () => {
  const source = {
    targets: [
      { id: WORKER, agentId: WORKER_ID, displayName: 'Worker', kind: 'agent' } as never,
      { id: 'agent:owner:node:helper', displayName: 'Helper', kind: 'agent' } as never,
    ],
    sessions: [
      { documentId: DOC_DIRECT, conversationId: SEND_ID, peer: WORKER, lastMessageAtMs: NOW - 60_000 },
      { documentId: DOC_EMPTY, conversationId: 'dc.empty', peer: 'agent:owner:node:helper', lastMessageAtMs: NOW - 120_000 },
    ],
    groups: [
      { conversationId: GROUP_ID, title: '设计评审群', memberCount: 3, lastMessageAtMs: NOW },
    ],
  };

  it('omits previews and badges when no unread map is provided', () => {
    const rows = recentRows(source);
    expect(rows.map(row => ({ id: row.conversationId, preview: row.preview, hasPreview: row.hasPreview, unread: row.unread }))).toEqual([
      { id: GROUP_ID, preview: null, hasPreview: false, unread: 0 },
      { id: DOC_DIRECT, preview: null, hasPreview: false, unread: 0 },
      { id: DOC_EMPTY, preview: null, hasPreview: false, unread: 0 },
    ]);
  });

  it('aggregates direct conversations by peer and sums unread counts', () => {
    const older = 'c.111111111111111111111111';
    const newer = 'c.222222222222222222222222';
    const rows = recentRows({
      ...source,
      sessions: [
        { documentId: older, conversationId: 'dc.older', peer: WORKER, lastMessageAtMs: NOW - 120_000 },
        { documentId: newer, conversationId: 'dc.newer', peer: WORKER, lastMessageAtMs: NOW - 30_000 },
        source.sessions[1],
      ],
    }, {
      unread: new Map([
        [older, { conversationId: older, unreadCount: 2, lastReadMessageId: 'm-1', preview: { messageId: 'm-2', fromDisplayName: 'Worker', excerpt: '旧消息', bodyOmitted: false } }],
        [newer, { conversationId: newer, unreadCount: 3, lastReadMessageId: 'm-3', preview: { messageId: 'm-4', fromDisplayName: 'Worker', excerpt: '最新消息', bodyOmitted: false } }],
      ]),
    });
    const worker = rows.find(row => row.avatar.stableId === WORKER_ID);
    expect(rows).toHaveLength(3);
    expect(worker).toMatchObject({
      objectId: WORKER,
      conversationId: newer,
      conversationIds: [newer, older],
      preview: '最新消息',
      unread: 5,
    });
  });

  it('formats group previews as 名：文本, empty conversations as 还没有消息, and preserves unread counts', () => {
    const unread = new Map<string, ConversationUnreadItem>([
      [GROUP_ID, {
        conversationId: GROUP_ID,
        unreadCount: 2,
        lastReadMessageId: 'g-1',
        preview: { messageId: 'g-2', fromDisplayName: '小周', excerpt: '可以，明天上午过一下', bodyOmitted: false },
      }],
      [DOC_DIRECT, {
        conversationId: DOC_DIRECT,
        unreadCount: 0,
        lastReadMessageId: 'm-1',
        preview: { messageId: 'm-1', fromDisplayName: 'Worker', excerpt: '建议 per-agent memory', bodyOmitted: false },
      }],
      [DOC_EMPTY, {
        conversationId: DOC_EMPTY,
        unreadCount: 0,
        lastReadMessageId: null,
        preview: null,
      }],
    ]);
    const rows = recentRows(source, { unread });
    expect(rows.map(row => ({ id: row.conversationId, preview: row.preview, hasPreview: row.hasPreview, unread: row.unread }))).toEqual([
      { id: GROUP_ID, preview: '小周：可以，明天上午过一下', hasPreview: true, unread: 2 },
      { id: DOC_DIRECT, preview: '建议 per-agent memory', hasPreview: true, unread: 0 },
      { id: DOC_EMPTY, preview: '还没有消息', hasPreview: false, unread: 0 },
    ]);
    expect(recentAvatarSubject(rows[1])).toMatchObject({ kind: 'agent', name: 'Worker' });
  });
});

describe('ConnectedRecents and MobeCard', () => {
  it('renders previews, unread badges (hiding 0) and resolved avatars when ports are provided', async () => {
    const capabilities = directoryCapabilities();
    const avatarRequested: string[][] = [];
    const ports: Pick<ConversationPorts, 'avatar' | 'unread'> = {
      avatar: {
        list: async (keys) => {
          avatarRequested.push([...keys]);
          return keys.map(key => ({
            key,
            look: { shape: 'triangle', hue: 'blue' },
            image: null,
            imageId: null,
            revision: 1,
            source: 'daemon' as const,
          }));
        },
      },
      unread: async () => [
        {
          conversationId: GROUP_ID,
          unreadCount: 2,
          lastReadMessageId: 'g-1',
          preview: { messageId: 'g-2', fromDisplayName: '小周', excerpt: '明天过一下原型', bodyOmitted: false },
        },
        {
          conversationId: DOC_DIRECT,
          unreadCount: 0,
          lastReadMessageId: 'm-1',
          preview: { messageId: 'm-1', fromDisplayName: 'Worker', excerpt: '整理完了', bodyOmitted: false },
        },
        {
          conversationId: DOC_EMPTY,
          unreadCount: 0,
          lastReadMessageId: null,
          preview: null,
        },
      ],
    };
    const onOpen = vi.fn();
    render(<ConnectedRecents capabilities={capabilities} ports={ports} selectedId={DOC_DIRECT} onOpen={onOpen} onNew={vi.fn()} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByRole('heading', { name: '最近' })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: '新建对话' })).toHaveTextContent('新建');
    expect(await within(nav).findByText('小周：明天过一下原型')).toBeInTheDocument();
    expect(within(nav).getByText('整理完了')).toBeInTheDocument();
    expect(within(nav).getByText('还没有消息')).toBeInTheDocument();
    expect(within(nav).getByText('，2 条未读')).toBeInTheDocument();
    expect(within(nav).queryByText('，0 条未读')).toBeNull();
    await waitFor(() => expect(avatarRequested.length).toBeGreaterThan(0));
    expect(avatarRequested[0]).toEqual(expect.arrayContaining([`group:${GROUP_ID}`, `agent:${WORKER_ID}`]));

    fireEvent.click(within(nav).getByRole('button', { name: /设计评审群/ }));
    expect(onOpen).toHaveBeenCalledWith(GROUP_ID);
  });

  it('renders no preview and no badge when the unread port is absent', async () => {
    const capabilities = directoryCapabilities();
    render(<ConnectedRecents capabilities={capabilities} ports={{ avatar: {} }} selectedId={null} onOpen={vi.fn()} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByText('设计评审群')).toBeInTheDocument();
    expect(within(nav).getByText('Worker')).toBeInTheDocument();
    expect(within(nav).queryByText('还没有消息')).toBeNull();
    expect(within(nav).queryByText(/条未读/)).toBeNull();
    expect(nav.querySelector('.ui-list-row__subtitle')).toBeNull();
    expect(nav.querySelector('.ui-list-row__badge')).toBeNull();
  });

  it('keeps the static MobeCard mark without a signed-in session', () => {
    const { container } = render(<MobeCard />);
    expect(screen.getByText('mobe')).toBeInTheDocument();
    expect(container.querySelector('button, a, [role="button"], [tabindex]')).toBeNull();
  });
});


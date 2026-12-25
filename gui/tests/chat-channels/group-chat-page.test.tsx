/**
 * Decision record (P1 layer G, 2026-12-09):
 * - Covers read-only group chat rendering on `ConnectedRecents` + `useChatController` + `ChatView`:
 *   recents ordering without availability badges, inline Chinese membership rows, replies, inline `@Name`
 *   mention tokens, absent composer without `groupPost`, opening the group object panel from the subject pill,
 *   inline system rows in direct conversations, omitting groups when empty and confirmed, `loadMore`,
 *   unconfirmed directory and retry, `DAEMON_UNAVAILABLE` retaining messages with a stale notice and retry,
 *   and `CONVERSATION_NOT_MEMBER`.
 * - jsdom evidence with hand-written ports only; it proves neither a real daemon nor a browser.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { HttpError, reportDaemonUpdated } from '../../src/client';
import { ChatView, ConnectedRecents, useChatController } from '../../src/features/chat';
import type { GroupChatReadApi, HistoryPage, MessageReadApi } from '../../src/features/chat-channels';
import type { GuiRoute, ObjectPanelSubject } from '../../src/state/routes';

const OWNER = 'user:alice';
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const REVIEWER_ID = 'a.revieweraaaaaaaaaaaaaaaaaa';
const WORKER_URI = 'agent:alice:node:worker';

const groupHead = {
  conversationId: GROUP_ID,
  title: 'release',
  memberCount: 3,
  lastMessageAtMs: 5000,
};

const groupEntries: HistoryPage['entries'] = [
  {
    kind: 'message', messageId: 'm-1', conversationId: GROUP_ID, from: OWNER, to: GROUP_ID,
    intent: 'request', createdAtMs: 1000, message: 'alice created the group "release"', origin: {},
    messageClass: 'system', system: { event: 'created', memberId: OWNER },
  },
  {
    kind: 'message', messageId: 'm-2', conversationId: GROUP_ID, from: OWNER, to: GROUP_ID,
    intent: 'request', createdAtMs: 1001, message: 'alice added worker', origin: {},
    messageClass: 'system', system: { event: 'member-added', memberId: WORKER_ID },
  },
  {
    kind: 'message', messageId: 'm-3', conversationId: GROUP_ID, from: OWNER, to: GROUP_ID,
    intent: 'request', createdAtMs: 1002, message: 'alice removed reviewer', origin: {},
    messageClass: 'system', system: { event: 'member-removed', memberId: REVIEWER_ID },
  },
  {
    kind: 'message', messageId: 'm-4', conversationId: GROUP_ID, from: REVIEWER_ID, to: GROUP_ID,
    intent: 'request', createdAtMs: 1003, message: 'reviewer left', origin: {},
    messageClass: 'system', system: { event: 'member-left', memberId: REVIEWER_ID },
  },
  {
    kind: 'message', messageId: 'm-5', conversationId: GROUP_ID, from: OWNER, to: GROUP_ID,
    intent: 'request', createdAtMs: 2000, message: 'please cut the release', origin: {},
    messageClass: 'interaction',
  },
  {
    kind: 'message', messageId: 'm-6', conversationId: GROUP_ID, from: WORKER_ID, to: GROUP_ID,
    intent: 'reply', createdAtMs: 3000, message: 'tag is pushed @你 @a.deletedaaaaaaaaaaaaaaaaaaa', origin: {},
    messageClass: 'interaction',
    replyTo: { messageId: 'm-5', from: OWNER, excerpt: 'please cut the release' },
    mentions: [OWNER, 'a.deletedaaaaaaaaaaaaaaaaaaa'],
  },
];

function makeCapabilities(overrides: {
  conversations?: MessageReadApi['conversations'];
  groupHistory?: GroupChatReadApi['history'];
  directHistory?: MessageReadApi['history'];
  withGroupPort?: boolean;
} = {}): GuiCapabilities {
  const read: MessageReadApi = {
    query: async () => [],
    conversations: overrides.conversations ?? (async () => ({
      entries: [{ documentId: 'c.1', conversationId: 'conv-1', peer: WORKER_URI, lastMessageAtMs: 100 }],
      groups: [groupHead],
      nextCursor: null,
      recordAvailable: true,
    })),
    history: overrides.directHistory ?? (async () => ({
      entries: [{
        kind: 'message', messageId: 'd-1', conversationId: 'conv-1', from: WORKER_URI, to: OWNER,
        intent: 'request', createdAtMs: 100, message: 'PAC dispatch', origin: {}, messageClass: 'system',
      }],
      nextCursor: null,
    })),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...createWebGuiCapabilities(),
    chatTargets: async () => [{
      targetKind: 'agent', targetUri: WORKER_URI, actor: WORKER_URI, deliverable: true,
      agentId: WORKER_ID, displayName: 'worker', status: 'online',
    }],
    messageRead: read,
    ...(overrides.withGroupPort === false ? {} : {
      groupChatRead: {
        history: overrides.groupHistory ?? (async () => ({ entries: groupEntries, nextCursor: null })),
      },
    }),
    chatSession: { actor: OWNER, generation: 'g-1' },
  };
}

function ChatShell({
  capabilities,
  initialConversationId = null,
  openPanel = vi.fn(),
}: {
  readonly capabilities: GuiCapabilities;
  readonly initialConversationId?: string | null;
  readonly openPanel?: (subject: ObjectPanelSubject) => void;
}) {
  const [conversationId, setConversationId] = useState<string | null>(initialConversationId);
  const navigate = (route: GuiRoute) => {
    if (route.page === 'chat') setConversationId(route.conversationId ?? null);
  };
  const chat = useChatController({
    capabilities,
    route: conversationId ? { conversationId } : {},
    navigate,
    openPanel,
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

describe('ChatView and ConnectedRecents group chat read', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('lists groups in recents, renders messages/replies/mentions/Chinese membership rows without a composer, and opens group panel', async () => {
    const openPanel = vi.fn();
    render(<ChatShell capabilities={makeCapabilities()} openPanel={openPanel} />);

    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    const rows = Array.from(nav.querySelectorAll<HTMLLIElement>('[data-conversation-id]'));
    expect(rows.map((row) => row.getAttribute('data-conversation-id'))).toEqual([GROUP_ID, 'c.1']);
    const groupButton = within(nav).getByRole('button', { name: /release/ });
    expect(groupButton.querySelector('.badge')).toBeNull();

    fireEvent.click(groupButton);
    const list = await screen.findByRole('list', { name: '消息' });
    expect(await within(list).findByText('你创建了群聊「release」')).toBeVisible();
    expect(within(list).getByText('你添加了 worker')).toBeVisible();
    expect(within(list).getByText(`你移除了 ${REVIEWER_ID}`)).toBeVisible();
    expect(within(list).getByText(`${REVIEWER_ID} 退出了群聊`)).toBeVisible();
    const requestRow = list.querySelector<HTMLLIElement>('[data-message-id="m-5"]')!;
    expect(within(requestRow).getByText('please cut the release')).toBeVisible();
    const replyRow = list.querySelector<HTMLLIElement>('[data-message-id="m-6"]')!;
    expect(within(replyRow).getByText(/tag is pushed/)).toBeVisible();
    const quoteButton = within(replyRow).getByRole('button', { name: '查看原消息：你' });
    expect(within(quoteButton).getByText('please cut the release')).toBeVisible();
    const mentions = Array.from(replyRow.querySelectorAll('.chat-message__mention')).map((node) => node.textContent);
    expect(mentions).toEqual(['@你', '@a.deletedaaaaaaaaaaaaaaaaaaa']);
    expect(within(replyRow).getByText('worker')).toBeVisible();
    expect(screen.queryByRole('textbox', { name: '发消息' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '发送' })).not.toBeInTheDocument();
    expect(screen.getByText('当前连接不能发消息，只能查看。')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: '打开对象面板' }));
    expect(openPanel).toHaveBeenCalledWith({ kind: 'group', conversationId: GROUP_ID });

    fireEvent.click(within(nav).getByRole('button', { name: /worker/ }));
    const directList = await screen.findByRole('list', { name: '消息' });
    const eventRow = await within(directList).findByText('PAC dispatch');
    expect(eventRow).toHaveClass('chat-stream__event');
  });

  it('omits group rows from recents when there are no groups and recordAvailable is true', async () => {
    render(
      <ChatShell
        capabilities={makeCapabilities({
          conversations: async () => ({
            entries: [{ documentId: 'c.1', conversationId: 'conv-1', peer: WORKER_URI, lastMessageAtMs: 100 }],
            groups: [],
            nextCursor: null,
            recordAvailable: true,
          }),
        })}
      />,
    );
    const nav = await screen.findByRole('navigation', { name: '最近对话' });
    expect(within(nav).getByRole('button', { name: /worker/ })).toBeVisible();
    const ids = Array.from(nav.querySelectorAll<HTMLLIElement>('[data-conversation-id]')).map((row) =>
      row.getAttribute('data-conversation-id'),
    );
    expect(ids).toEqual(['c.1']);
  });

  it('shows an unconfirmed directory and lets the user retry until the daemon confirms it', async () => {
    const conversations = vi.fn<MessageReadApi['conversations']>();
    conversations.mockResolvedValueOnce({ entries: [], groups: [], nextCursor: null, recordAvailable: false });
    conversations.mockResolvedValue({ entries: [], groups: [], nextCursor: null, recordAvailable: true });
    render(<ChatShell capabilities={makeCapabilities({ conversations })} />);
    expect(await screen.findByText('对话列表尚未确认')).toBeVisible();
    expect(screen.queryByText('还没有对话')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('还没有对话')).toBeVisible();
    expect(conversations).toHaveBeenCalledTimes(2);
  });

  it('says in the list that mobe was updated, with and without conversations', async () => {
    const notice = 'mobe 已更新，请退出后重新打开。数据不受影响。';
    const conversations = vi.fn<MessageReadApi['conversations']>();
    conversations.mockResolvedValueOnce({ entries: [], groups: [], nextCursor: null, recordAvailable: false });
    conversations.mockResolvedValue({
      entries: [{ documentId: 'c.1', conversationId: 'conv-1', peer: WORKER_URI, lastMessageAtMs: 100 }],
      groups: [], nextCursor: null, recordAvailable: true,
    });
    render(<ChatShell capabilities={makeCapabilities({ conversations })} />);
    expect(await screen.findByText('对话目录暂时读不到。')).toBeVisible();
    try {
      act(() => reportDaemonUpdated(true));
      expect(screen.getByText(notice)).toBeVisible();
      expect(screen.queryByText('对话目录暂时读不到。')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: '重试' }));
      const nav = await screen.findByRole('navigation', { name: '最近对话' });
      expect(within(nav).getByRole('button', { name: /worker/ })).toBeVisible();
      expect(within(nav).getByText(notice)).toBeVisible();
    } finally {
      act(() => reportDaemonUpdated(false));
    }
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
  });

  it('supports loadMore, DAEMON_UNAVAILABLE with retained messages, and CONVERSATION_NOT_MEMBER', async () => {
    let mode: 'ok' | 'unavailable' = 'ok';
    const historyCalls = vi.fn(async (_id: string, cursor?: string) => {
      if (mode === 'unavailable') {
        throw new HttpError('DAEMON_UNAVAILABLE', 'unavailable', 503, {
          method: 'conversations.history', requestId: 'r-2', status: 503, dispatch: 'dispatched',
          catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
        });
      }
      if (cursor === 'older-1') {
        return {
          entries: [{ ...groupEntries[4], messageId: 'm-0', message: 'earlier request', createdAtMs: 500 }],
          nextCursor: null,
        };
      }
      return { entries: [groupEntries[4]], nextCursor: 'older-1', nextOlderCursor: 'older-1' };
    });

    const first = render(<ChatShell capabilities={makeCapabilities({ groupHistory: historyCalls })} initialConversationId={GROUP_ID} />);
    expect(await screen.findByText('please cut the release')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: '加载更多消息' }));
    expect(await screen.findByText('earlier request')).toBeVisible();

    mode = 'unavailable';
    fireEvent.click(screen.getByRole('button', { name: '刷新消息' }));
    expect(await screen.findByText(/DAEMON_UNAVAILABLE/)).toBeVisible();
    expect(screen.getByText('please cut the release')).toBeVisible();
    first.unmount();

    const notMemberHistory = vi.fn(async () => {
      throw new HttpError('CONVERSATION_NOT_MEMBER', 'removed', 403, {
        method: 'conversations.history', requestId: 'r-1', status: 403, dispatch: 'dispatched',
        catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
      });
    });
    render(<ChatShell capabilities={makeCapabilities({ groupHistory: notMemberHistory })} initialConversationId={GROUP_ID} />);
    expect(await screen.findByText('暂时无法访问群聊。')).toBeVisible();
    expect(screen.getByText('请检查网络连接和群成员资格后重试。')).toBeVisible();
    await waitFor(() => expect(screen.queryByRole('textbox', { name: '发消息' })).toBeNull());
  });

  it('recovers from a stale group read when the user retries', async () => {
    const history = vi.fn<GroupChatReadApi['history']>();
    history.mockResolvedValueOnce({ entries: [groupEntries[4]], nextCursor: null });
    history.mockRejectedValueOnce(new HttpError('DAEMON_UNAVAILABLE', 'unavailable', 503, {
      method: 'conversations.history', requestId: null, status: 503, dispatch: 'dispatched',
      catalogDigest: null, attempts: 1, startedAt: 1, durationMs: 1,
    }));
    history.mockResolvedValue({
      entries: [groupEntries[4], { ...groupEntries[5], replyTo: undefined, message: 'new history after retry' }],
      nextCursor: null,
    });
    render(<ChatShell capabilities={makeCapabilities({ groupHistory: history })} initialConversationId={GROUP_ID} />);
    expect(await screen.findByText('please cut the release')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '刷新消息' }));
    expect(await screen.findByText(/DAEMON_UNAVAILABLE/)).toBeVisible();
    expect(screen.getByText('please cut the release')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('new history after retry')).toBeVisible();
    expect(screen.getByText('please cut the release')).toBeVisible();
    expect(screen.queryByText(/DAEMON_UNAVAILABLE/)).not.toBeInTheDocument();
    expect(history).toHaveBeenCalledTimes(3);
  });

  it('renders structured mentions without duplicating an inline mention', async () => {
    const caps = makeCapabilities({ groupHistory: async () => ({
      entries: groupEntries.map(entry => entry.messageId === 'm-6'
        ? { ...entry, message: '@你 tag is pushed' } : entry),
      nextCursor: null,
    }) });
    render(<ChatShell capabilities={caps} />);
    fireEvent.click(await screen.findByRole('button', { name: /release/ }));
    const list = await screen.findByRole('list', { name: '消息' });
    const row = list.querySelector<HTMLLIElement>('[data-message-id="m-6"]')!;
    expect(within(row).getAllByText('@你')).toHaveLength(1);
    expect(within(row).getByText('@a.deletedaaaaaaaaaaaaaaaaaaa')).toBeVisible();
  });
});

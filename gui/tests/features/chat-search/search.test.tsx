/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.10, §1.19a, §5.1, layer D):
 * - Pins pure search matching (empty query → first 4, non-empty → up to 9 case-insensitive matches on title and
 *   real preview only, bold segment splitting, whole `mobe://` detection) and controller behavior (filtering with
 *   and without unread port, Enter/click opening chat and closing popover, pasting a whole `mobe://` reference
 *   closing popover and navigating to feed).
 * - jsdom evidence with hand-written ports only.
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import type { ConversationPorts, RecentRow } from '../../../src/features/chat';
import {
  SearchView,
  highlightSegments,
  searchViewModel,
  useSearchController,
  wholeMobeReference,
} from '../../../src/features/chat-search';
import type { MessageReadApi } from '../../../src/features/chat-channels';
import type { GuiRoute } from '../../../src/state/routes';

const NOW = new Date(2026, 11, 9, 20, 0).getTime();

function row(index: number, overrides: Partial<RecentRow> = {}): RecentRow {
  const id = `c.row${String(index).padStart(2, '0')}`;
  return {
    conversationId: id,
    kind: 'direct',
    title: `对话 ${index}`,
    avatar: { kind: 'agent', stableId: id, key: `agent:${id}` },
    lastMessageAtMs: NOW - index * 1000,
    preview: null,
    hasPreview: false,
    unread: 0,
    ...overrides,
  };
}

function searchCapabilities(): GuiCapabilities {
  const targets = Array.from({ length: 6 }, (_, index) => ({
    targetKind: 'agent',
    targetUri: `agent:owner:node:a${index}`,
    actor: `agent:owner:node:a${index}`,
    deliverable: true,
    agentId: `a.agent${String(index).padStart(21, 'a')}`,
    displayName: index === 0 ? 'Research' : index === 1 ? 'Code' : `Agent ${index}`,
  }));
  const read: MessageReadApi = {
    query: async () => [],
    conversations: async () => ({
      entries: targets.map((target, index) => ({
        documentId: `c.doc${index}`,
        conversationId: `dc.doc${index}`,
        peer: target.targetUri,
        lastMessageAtMs: NOW - index * 60_000,
      })),
      groups: [],
      nextCursor: null,
      recordAvailable: true,
    }),
    history: async () => ({ entries: [], nextCursor: null, recordAvailable: true }),
    lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
  };
  return {
    ...createWebGuiCapabilities(),
    messageRead: read,
    chatTargets: async () => targets,
    chatSession: { actor: 'user:owner', generation: 'one' },
  };
}

function SearchHarness({
  capabilities,
  ports,
  navigate,
  closePopover,
}: {
  readonly capabilities: GuiCapabilities;
  readonly ports?: Pick<ConversationPorts, 'avatar' | 'unread'>;
  readonly navigate: (route: GuiRoute) => void;
  readonly closePopover: () => void;
}) {
  const view = useSearchController({ capabilities, ports, navigate, closePopover });
  return <SearchView {...view} />;
}

describe('search-view-model pure helpers', () => {
  it('lists the first 4 rows on empty query and caps search matches at 9', () => {
    const twelve = Array.from({ length: 12 }, (_, index) =>
      row(index, { title: `Memory ${index}`, preview: `detail ${index}`, hasPreview: true }));
    const initial = searchViewModel({ directoryStatus: 'ready', rows: twelve, query: '' });
    expect(initial.status).toBe('ready');
    expect(initial.results.map((r) => r.conversationId)).toEqual(['c.row00', 'c.row01', 'c.row02', 'c.row03']);

    const queried = searchViewModel({ directoryStatus: 'ready', rows: twelve, query: 'MEMORY' });
    expect(queried.status).toBe('ready');
    expect(queried.results).toHaveLength(9);
  });

  it('matches real previews case-insensitively and ignores placeholder previews without unread data', () => {
    const rows = [
      row(0, { title: 'Research', preview: '建议 per-agent memory', hasPreview: true }),
      row(1, { title: 'EmptyChat', preview: '还没有消息', hasPreview: false }),
      row(2, { title: 'NoUnreadPort', preview: null, hasPreview: false }),
    ];
    const byPreview = searchViewModel({ directoryStatus: 'ready', rows, query: 'MEMORY' });
    expect(byPreview.results.map((r) => r.conversationId)).toEqual(['c.row00']);

    const placeholder = searchViewModel({ directoryStatus: 'ready', rows, query: '没有消息' });
    expect(placeholder.status).toBe('empty');
    expect(placeholder.results).toEqual([]);
  });

  it('splits matched substrings cleanly and detects only whole mobe:// references', () => {
    expect(highlightSegments('建议 per-agent Memory 架构', 'memory')).toEqual([
      { text: '建议 per-agent ', match: false },
      { text: 'Memory', match: true },
      { text: ' 架构', match: false },
    ]);
    expect(wholeMobeReference('  mobe://acme/feed/post-1  ')).toBe('mobe://acme/feed/post-1');
    expect(wholeMobeReference('看看 mobe://acme/feed/post-1')).toBeNull();
    expect(wholeMobeReference('https://example.invalid/feed')).toBeNull();
    expect(wholeMobeReference('mobe://')).toBeNull();
  });
});

describe('useSearchController and SearchView', () => {
  it('passes a missing conversation query to the directory', async () => {
    const navigate = vi.fn();
    const closePopover = vi.fn();
    render(<SearchHarness capabilities={searchCapabilities()} ports={{ avatar: {} }} navigate={navigate} closePopover={closePopover} />);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' Alice ' } });
    fireEvent.click(await screen.findByRole('button', { name: '在通讯录查找 Alice' }));
    expect(navigate).toHaveBeenCalledWith({ page: 'contacts', query: 'Alice' });
    expect(closePopover).toHaveBeenCalledOnce();
  });

  it('offers matching local destinations and opens them with the keyboard', async () => {
    const navigate = vi.fn();
    const closePopover = vi.fn();
    render(<SearchHarness capabilities={searchCapabilities()} ports={{ avatar: {} }} navigate={navigate} closePopover={closePopover} />);
    const input = screen.getByRole('searchbox', { name: '搜索对话' });
    fireEvent.change(input, { target: { value: '用户设置' } });
    await screen.findByRole('button', { name: '用户设置' });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(navigate).toHaveBeenCalledWith({ page: 'settings' });
    expect(closePopover).toHaveBeenCalledOnce();
  });
  it('shows the first 4 recent conversations, filters by preview with bold highlights, and opens on Enter', async () => {
    const capabilities = searchCapabilities();
    const ports: Pick<ConversationPorts, 'avatar' | 'unread'> = {
      avatar: {},
      unread: async () => [
        {
          conversationId: 'c.doc0',
          unreadCount: 0,
          lastReadMessageId: 'm-1',
          preview: { messageId: 'm-1', fromDisplayName: 'Research', excerpt: '建议 per-agent memory 架构', bodyOmitted: false },
        },
        {
          conversationId: 'c.doc1',
          unreadCount: 1,
          lastReadMessageId: null,
          preview: { messageId: 'm-2', fromDisplayName: 'Code', excerpt: 'exponential backoff 重连', bodyOmitted: false },
        },
      ],
    };
    const navigate = vi.fn();
    const closePopover = vi.fn();
    render(<SearchHarness capabilities={capabilities} ports={ports} navigate={navigate} closePopover={closePopover} />);

    const input = screen.getByRole('searchbox', { name: '搜索对话' });
    expect(input).toHaveAttribute('placeholder', '搜索对话');
    expect(input).toHaveFocus();

    await waitFor(() => expect(screen.getAllByRole('button')).toHaveLength(4));
    expect(await screen.findByText(/per-agent memory/)).toBeInTheDocument();

    fireEvent.change(input, { target: { value: 'memory' } });
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(within(buttons[0]).getByText('memory').tagName).toBe('STRONG');

    fireEvent.keyDown(input, { key: 'Enter' });
    expect(closePopover).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: 'c.doc0' });
  });

  it('matches only names when the unread port is absent and shows 没有匹配的对话 when nothing matches', async () => {
    const capabilities = searchCapabilities();
    const navigate = vi.fn();
    const closePopover = vi.fn();
    render(<SearchHarness capabilities={capabilities} ports={{ avatar: {} }} navigate={navigate} closePopover={closePopover} />);

    const input = screen.getByRole('searchbox', { name: '搜索对话' });
    await waitFor(() => expect(screen.getAllByRole('button')).toHaveLength(4));

    fireEvent.change(input, { target: { value: 'memory' } });
    expect(screen.getByText('没有匹配的对话')).toBeInTheDocument();

    fireEvent.change(input, { target: { value: 'code' } });
    fireEvent.click(screen.getByRole('button', { name: /Code/ }));
    expect(closePopover).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: 'c.doc1' });
  });

  it('closes the popover and navigates to feed when a whole mobe:// reference is pasted', async () => {
    const capabilities = searchCapabilities();
    const navigate = vi.fn();
    const closePopover = vi.fn();
    render(<SearchHarness capabilities={capabilities} navigate={navigate} closePopover={closePopover} />);

    const input = screen.getByRole('searchbox', { name: '搜索对话' });
    await waitFor(() => expect(screen.getAllByRole('button')).toHaveLength(4));
    fireEvent.paste(input, {
      clipboardData: { getData: () => '  mobe://space-1/feed/post-42  ' },
    });
    expect(closePopover).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith({ page: 'feed', shareLink: 'mobe://space-1/feed/post-42' });

    navigate.mockClear();
    closePopover.mockClear();
    fireEvent.paste(input, {
      clipboardData: { getData: () => '看看 mobe://space-1/feed/post-42' },
    });
    expect(closePopover).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });
});

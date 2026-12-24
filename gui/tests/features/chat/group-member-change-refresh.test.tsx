/**
 * Decision record (#1896, 2026-12-23):
 * - Covers background member refresh driven by group history membership events in `useChatController`:
 *   initial history load ignores old membership records, a newly arriving `member-added` / `member-removed` /
 *   `member-left` triggers one background `conversations.get` even when the group panel is closed (once
 *   members have been read at least once), the same record never retriggers, consecutive records coalesce
 *   into one read, older history pages (`loadMore`) do not trigger, never-loaded groups do not incur extra
 *   requests, and unmount or group switching cancels pending refreshes.
 * - Uses fake timers and hand-written ports in jsdom.
 */
import { act, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { useChatController, useGroupPanel } from '../../../src/features/chat';
import type { GroupChatReadApi, GroupDetail, GroupMember, HistoryPage } from '../../../src/features/chat-channels';

type HistoryEntry = HistoryPage['entries'][number];

const OWNER = 'user:alice';
const BOB = 'user:bob';
const CAROL = 'user:carol';
const WORKER_ID = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const GROUP_A = 'g.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const GROUP_B = 'g.bbbbbbbbbbbbbbbbbbbbbbbbbb';

function makeMember(memberId: string, kind: 'user' | 'agent', displayName: string): GroupMember {
  return { memberId, kind, displayName, manager: memberId === OWNER, joinedAtMs: 1_000, addedBy: OWNER };
}

function makeDetail(conversationId: string, members: readonly GroupMember[]): GroupDetail {
  return {
    conversationId,
    title: conversationId === GROUP_A ? 'Group A' : 'Group B',
    createdBy: OWNER,
    createdAtMs: 1_000,
    self: OWNER,
    canManageMembers: true,
    members,
  };
}

function systemEntry(
  conversationId: string,
  messageId: string,
  createdAtMs: number,
  event: 'created' | 'member-added' | 'member-removed' | 'member-left',
  memberId: string,
): HistoryEntry {
  return {
    kind: 'message',
    messageId,
    conversationId,
    from: OWNER,
    to: conversationId,
    intent: 'request',
    createdAtMs,
    message: `${event} ${memberId}`,
    origin: {},
    messageClass: 'system',
    system: { event, memberId },
  };
}

function chatEntry(conversationId: string, messageId: string, createdAtMs: number, text: string): HistoryEntry {
  return {
    kind: 'message',
    messageId,
    conversationId,
    from: WORKER_ID,
    to: conversationId,
    intent: 'reply',
    createdAtMs,
    message: text,
    origin: {},
    messageClass: 'interaction',
  };
}

function createHarness() {
  const watchers = new Map<string, Set<(kind: 'history' | 'reset' | 'interrupted') => void>>();
  const historyByGroup = new Map<string, HistoryEntry[]>([
    [GROUP_A, [
      systemEntry(GROUP_A, 'm-1', 1_000, 'created', OWNER),
      systemEntry(GROUP_A, 'm-2', 1_100, 'member-added', WORKER_ID),
    ]],
    [GROUP_B, [
      systemEntry(GROUP_B, 'b-1', 1_000, 'created', OWNER),
    ]],
  ]);
  const olderPages = new Map<string, HistoryPage>();
  const detailByGroup = new Map<string, GroupDetail>([
    [GROUP_A, makeDetail(GROUP_A, [makeMember(OWNER, 'user', 'alice'), makeMember(WORKER_ID, 'agent', 'worker')])],
    [GROUP_B, makeDetail(GROUP_B, [makeMember(OWNER, 'user', 'alice')])],
  ]);
  const getGroup = vi.fn(async (conversationId: string) => detailByGroup.get(conversationId)!);
  const groupHistory = vi.fn<GroupChatReadApi['history']>(async (conversationId, cursor, mode): Promise<HistoryPage> => {
    if (mode === 'older' && cursor) {
      return olderPages.get(conversationId) ?? { entries: [], nextCursor: null };
    }
    return {
      entries: [...(historyByGroup.get(conversationId) ?? [])],
      nextCursor: olderPages.has(conversationId) ? 'cursor-older' : null,
    };
  });

  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    messageRead: {
      query: async () => [],
      conversations: async () => ({
        entries: [],
        groups: [
          { conversationId: GROUP_A, title: 'Group A', memberCount: 2, lastMessageAtMs: 2_000 },
          { conversationId: GROUP_B, title: 'Group B', memberCount: 1, lastMessageAtMs: 2_000 },
        ],
        nextCursor: null,
        recordAvailable: true,
      }),
      history: async () => ({ entries: [], nextCursor: null }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: {
      history: groupHistory,
    },
    groupPost: {
      post: vi.fn(),
    },
    groupAdmin: {
      createGroup: async () => { throw new Error('unused'); },
      getGroup,
      addMember: async () => { throw new Error('unused'); },
      removeMember: async () => { throw new Error('unused'); },
    },
    watchHistory: (documentId, onChange) => {
      const set = watchers.get(documentId) ?? new Set();
      set.add(onChange);
      watchers.set(documentId, set);
      return () => { set.delete(onChange); };
    },
    chatSession: { actor: OWNER, generation: 'g-1' },
  };

  function emitHistory(groupId: string) {
    watchers.get(groupId)?.forEach(listener => listener('history'));
  }

  return { capabilities, getGroup, groupHistory, historyByGroup, olderPages, detailByGroup, emitHistory };
}

function ControllerHost({
  capabilities,
  conversationId,
  panelOpen = false,
  onReady,
}: {
  readonly capabilities: GuiCapabilities;
  readonly conversationId: string;
  readonly panelOpen?: boolean;
  readonly onReady?: (controller: ReturnType<typeof useChatController>) => void;
}) {
  const controller = useChatController({
    capabilities,
    route: { conversationId },
    navigate: vi.fn(),
  });
  onReady?.(controller);
  return panelOpen ? <PanelProbe capabilities={capabilities} conversationId={conversationId} /> : null;
}

function PanelProbe({ capabilities, conversationId }: { readonly capabilities: GuiCapabilities; readonly conversationId: string }) {
  const panel = useGroupPanel({
    conversationId,
    capabilities,
    ports: undefined,
    canCall: () => true,
    canChangeAvatar: false,
    navigate: vi.fn(),
    openPanel: vi.fn(),
    notify: vi.fn(),
  });
  return <div data-testid="member-count">{panel.model.status === 'ready' ? panel.model.members.length : panel.model.status}</div>;
}

async function flushAsync() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe('group member refresh on history membership events', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('does not trigger getGroup for initial history records or for a group whose members were never loaded', async () => {
    vi.useFakeTimers();
    const { capabilities, getGroup, historyByGroup, emitHistory } = createHarness();

    render(<ControllerHost capabilities={capabilities} conversationId={GROUP_A} />);
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(getGroup).not.toHaveBeenCalled();

    historyByGroup.get(GROUP_A)!.push(systemEntry(GROUP_A, 'm-3', 2_000, 'member-added', BOB));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(getGroup).not.toHaveBeenCalled();
  });

  it('refreshes members once in the background when a new member-added arrives even with the panel closed, and never retriggers for the same record', async () => {
    vi.useFakeTimers();
    const { capabilities, getGroup, historyByGroup, detailByGroup, emitHistory } = createHarness();
    let latestController: ReturnType<typeof useChatController> | undefined;

    const view = render(
      <ControllerHost
        capabilities={capabilities}
        conversationId={GROUP_A}
        panelOpen={true}
        onReady={c => { latestController = c; }}
      />,
    );
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(1);
    expect(view.getByTestId('member-count')).toHaveTextContent('2');

    view.rerender(
      <ControllerHost
        capabilities={capabilities}
        conversationId={GROUP_A}
        panelOpen={false}
        onReady={c => { latestController = c; }}
      />,
    );
    await flushAsync();

    detailByGroup.set(GROUP_A, makeDetail(GROUP_A, [
      makeMember(OWNER, 'user', 'alice'),
      makeMember(WORKER_ID, 'agent', 'worker'),
      makeMember(BOB, 'user', 'bob'),
    ]));
    historyByGroup.get(GROUP_A)!.push(systemEntry(GROUP_A, 'm-3', 2_000, 'member-added', BOB));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    await flushAsync();

    expect(getGroup).toHaveBeenCalledTimes(2);
    expect(latestController?.model.composer.mentionCandidates?.items.map(item => item.id)).toContain(BOB);

    historyByGroup.get(GROUP_A)!.push(chatEntry(GROUP_A, 'm-4', 2_500, 'welcome'));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(getGroup).toHaveBeenCalledTimes(2);
  });

  it('coalesces consecutive membership change events into a single background refresh', async () => {
    vi.useFakeTimers();
    const { capabilities, getGroup, historyByGroup, emitHistory } = createHarness();

    const view = render(<ControllerHost capabilities={capabilities} conversationId={GROUP_A} panelOpen={true} />);
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(1);

    historyByGroup.get(GROUP_A)!.push(systemEntry(GROUP_A, 'm-3', 2_000, 'member-added', BOB));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });
    historyByGroup.get(GROUP_A)!.push(
      systemEntry(GROUP_A, 'm-4', 2_050, 'member-added', CAROL),
      systemEntry(GROUP_A, 'm-5', 2_060, 'member-removed', BOB),
    );
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(2);

    historyByGroup.get(GROUP_A)!.push(systemEntry(GROUP_A, 'm-6', 3_000, 'member-left', CAROL));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(3);
    view.unmount();
  });

  it('ignores historical membership events loaded via loadMore', async () => {
    vi.useFakeTimers();
    const { capabilities, getGroup, olderPages } = createHarness();
    olderPages.set(GROUP_A, {
      entries: [systemEntry(GROUP_A, 'm-0', 500, 'member-added', CAROL)],
      nextCursor: null,
    });
    let latestController: ReturnType<typeof useChatController> | undefined;

    render(
      <ControllerHost
        capabilities={capabilities}
        conversationId={GROUP_A}
        panelOpen={true}
        onReady={c => { latestController = c; }}
      />,
    );
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(1);

    await act(async () => {
      latestController?.actions.onLoadOlder?.();
    });
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(getGroup).toHaveBeenCalledTimes(1);
  });

  it('cancels a pending coalesced refresh when switching groups or unmounting', async () => {
    vi.useFakeTimers();
    const { capabilities, getGroup, historyByGroup, emitHistory } = createHarness();

    const view = render(<ControllerHost capabilities={capabilities} conversationId={GROUP_A} panelOpen={true} />);
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(1);

    historyByGroup.get(GROUP_A)!.push(systemEntry(GROUP_A, 'm-3', 2_000, 'member-added', BOB));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();

    view.rerender(<ControllerHost capabilities={capabilities} conversationId={GROUP_B} panelOpen={false} />);
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(getGroup).toHaveBeenCalledTimes(1);

    view.rerender(<ControllerHost capabilities={capabilities} conversationId={GROUP_A} panelOpen={false} />);
    await flushAsync();
    view.unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(getGroup).toHaveBeenCalledTimes(1);
  });

  it('refreshes on any newly arriving membershipEvent without depending on localized copy', async () => {
    vi.useFakeTimers();
    const { capabilities, getGroup, historyByGroup, emitHistory } = createHarness();
    historyByGroup.set(GROUP_A, []);

    render(<ControllerHost capabilities={capabilities} conversationId={GROUP_A} panelOpen={true} />);
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(1);

    historyByGroup.get(GROUP_A)!.push(systemEntry(GROUP_A, 'm-late-created', 2_000, 'created', OWNER));
    await act(async () => {
      emitHistory(GROUP_A);
    });
    await flushAsync();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    await flushAsync();
    expect(getGroup).toHaveBeenCalledTimes(2);
  });
});

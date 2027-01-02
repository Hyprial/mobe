/**
 * Decision record (slice #1550, 2026-12-21): the daemon answers `SUBMIT_OUTCOME_UNKNOWN` when a recap edit can be
 * proved neither saved nor absent. The edit was dispatched and answered, so only the code says it is undecided:
 * the notice asks to check the latest content, history is read again and nothing is sent a second time.
 */
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { createWebGuiCapabilities, type GuiCapabilities } from '../../../src/app/capabilities';
import { DomainError } from '../../../src/client';
import { ChatView, useChatController } from '../../../src/features/chat';
import type { GroupChatReadApi } from '../../../src/features/chat-channels';
import { useRecapController } from '../../../src/features/chat/impl/controller/use-recap-controller';
import type { RecapPorts } from '../../../src/features/chat/impl/ports';

it('reports an undecided edit as unknown and reads the history again', async () => {
  const editBlock = vi.fn(async () => {
    throw new DomainError('SUBMIT_OUTCOME_UNKNOWN', 'unknown', { commitState: 'unknown' }, {
      method: 'conversations.block.edit', requestId: 'r-1', status: 500, dispatch: 'dispatched',
      catalogDigest: 'd', attempts: 1, startedAt: 1, durationMs: 1,
    });
  });
  const ports: RecapPorts = { editBlock };
  const onMutated = vi.fn();
  const { result } = renderHook(() => useRecapController({
    ports, conversationId: 'g.recapoutcomeaaaaaaaaaaaaaa', report: vi.fn(), viewBlock: vi.fn(), onMutated,
  }));
  let saved: unknown;
  await act(async () => { saved = await result.current.actions.onEditRecap?.('b.1', { message: '新正文', tags: [] }); });
  expect(saved).toBe(false);
  expect(result.current.overlays.get('b.1')?.notice).toBe('编辑结果未知，请核对最新内容。');
  expect(onMutated).toHaveBeenCalledTimes(1);
  expect(editBlock).toHaveBeenCalledTimes(1);
});

const FIRST = 'g.aaaaaaaaaaaaaaaaaaaaaaaaaa';
const SECOND = 'g.bbbbbbbbbbbbbbbbbbbbbbbbbb';
const OWNER = 'user:alice';

type Publish = NonNullable<RecapPorts['setPublished']>;

function publication(status: 'accepted' | 'unknown' | 'refused' = 'accepted', receipt: Partial<Parameters<Publish>[0]> = {}) {
  const navigate = vi.fn();
  const toast = vi.fn<NonNullable<Parameters<typeof useChatController>[0]['toast']>>();
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  let publishedGroup: string | undefined;
  const setPublished = vi.fn<Publish>(async params => {
    await pending;
    if (status === 'refused') return { status, code: 'CALLER_NOT_AUTHORIZED' };
    publishedGroup = params.conversationId;
    if (status === 'unknown') return { status };
    return {
      status, value: { ...params, ...receipt, publishedBy: { id: OWNER, kind: 'user', displayName: 'Alice' }, publishedAtMs: 3000 },
    };
  });
  const recap = { setPublished };
  const history = vi.fn<GroupChatReadApi['history']>(async (conversationId, _cursor, mode) => ({
    entries: mode === 'after' ? [] : [{
      conversationId, kind: 'recap', messageId: 'b.recap', blockId: 'b.recap', from: OWNER, author: OWNER,
      to: conversationId, intent: 'reply', message: conversationId === FIRST ? '甲群小结' : '乙群小结',
      origin: {}, createdAtMs: 2000, published: conversationId === publishedGroup,
    }],
    headCursor: 'head', nextCursor: null,
  }));
  const capabilities: GuiCapabilities = {
    ...createWebGuiCapabilities(),
    chatSession: { actor: OWNER, generation: 'one' },
    messageRead: {
      query: async () => [],
      conversations: async () => ({
        entries: [], nextCursor: null,
        groups: [FIRST, SECOND].map(conversationId => ({ conversationId, title: conversationId, memberCount: 1, lastMessageAtMs: 2000 })),
      }),
      history: async () => ({ entries: [], nextCursor: null }),
      lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    },
    groupChatRead: { history },
    groupAdmin: {
      getGroup: async conversationId => ({
        conversationId, title: conversationId, createdBy: OWNER, self: OWNER, createdAtMs: 1000,
        members: [{ memberId: OWNER, kind: 'user', displayName: 'Alice', manager: true, joinedAtMs: 1000, addedBy: OWNER }],
      }),
      addMember: vi.fn(), removeMember: vi.fn(), createGroup: vi.fn(),
    },
  };
  function Group({ id, connection }: { readonly id: string; readonly connection: GuiCapabilities }) {
    const chat = useChatController({ capabilities: connection, route: { conversationId: id }, navigate, recap, toast });
    return <ChatView {...chat} />;
  }
  const { rerender } = render(<Group id={FIRST} connection={capabilities} />);
  const show = (id: string, chatSession?: GuiCapabilities['chatSession']) => rerender(
    <Group id={id} connection={chatSession ? { ...capabilities, chatSession } : capabilities} />,
  );
  return { navigate, toast, setPublished, history, show, finish };
}

it('opens the original group and block from the publish notice after switching groups', async () => {
  const { show, finish, toast, navigate, setPublished } = publication();
  fireEvent.click(await screen.findByRole('button', { name: '发布到动态' }));
  await act(async () => { finish(); });
  show(SECOND);
  await screen.findByText('乙群小结');
  expect(toast).toHaveBeenCalledWith('已发布到动态', expect.objectContaining({ label: '立即查看' }));
  toast.mock.calls[0][1]!.onSelect();
  expect(navigate).toHaveBeenLastCalledWith({ page: 'feed', block: { conversationId: FIRST, blockId: 'b.recap' } });
  expect(setPublished).toHaveBeenCalledTimes(1);
});

it.each(['accepted', 'unknown'] as const)('rereads the original block once after returning before a late %s answer', async status => {
  const { show, finish, toast, navigate, setPublished, history } = publication(status);
  fireEvent.click(await screen.findByRole('button', { name: '发布到动态' }));
  show(SECOND);
  await screen.findByText('乙群小结');
  show(FIRST);
  await screen.findByText('甲群小结');
  expect(await screen.findByRole('button', { name: '发布到动态' })).toBeDisabled();
  const read = history.getMockImplementation()!;
  let resume!: () => void;
  const waiting = new Promise<void>(resolve => { resume = resolve; });
  history.mockClear();
  history.mockImplementation(async (...args) => {
    if (args[2] === 'tail') await waiting;
    return read(...args);
  });
  await act(async () => { finish(); });
  await act(async () => { finish(); });
  show(FIRST);
  const pending = screen.getByRole('button', { name: '发布到动态' });
  expect(pending).toBeDisabled();
  fireEvent.click(pending);
  await act(async () => { resume(); });
  fireEvent.click(await screen.findByRole('button', { name: '查看动态' }));
  expect(history.mock.calls.filter(([, , mode]) => mode === 'tail').map(([group]) => group)).toEqual([FIRST]);
  expect(navigate).toHaveBeenLastCalledWith({ page: 'feed', block: { conversationId: FIRST, blockId: 'b.recap' } });
  expect(setPublished).toHaveBeenCalledExactlyOnceWith({
    conversationId: FIRST,
    blockId: 'b.recap',
    published: true,
    expectedMessage: '甲群小结',
    expectedTags: [],
    expectedEditedAtMs: null,
    expectedPublishedAtMs: null,
    expectedPublishedVersionMs: null,

  });
  expect(toast).not.toHaveBeenCalled();
});

it.each([
  ['other group', {}], ['changed actor', {}], ['new session', {}], ['refused', {}],
  ['wrong receipt group', { conversationId: SECOND }], ['wrong block', { blockId: 'b.different' }],
  ['wrong state', { published: false }],
] as const)('ignores a late publication for %s', async (reason, receipt) => {
  const { show, finish, toast, history, setPublished } = publication(reason === 'refused' ? 'refused' : 'accepted', receipt);
  fireEvent.click(await screen.findByRole('button', { name: '发布到动态' }));
  show(SECOND);
  await screen.findByText('乙群小结');
  if (reason !== 'other group') {
    show(FIRST, {
      actor: reason === 'changed actor' ? 'user:bob' : OWNER,
      generation: reason === 'new session' ? 'two' : 'one',
    });
    await screen.findByText('甲群小结');
  }
  history.mockClear();
  await act(async () => { finish(); });
  expect(history).not.toHaveBeenCalled();
  expect(toast).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: '查看动态' })).toBeNull();
  if (reason === 'other group') expect(await screen.findByRole('button', { name: '发布到动态' })).toBeEnabled();
  expect(setPublished).toHaveBeenCalledTimes(1);
});

import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { FeedBlocksApi, FeedRepliesPage, FeedRepliesQuery } from '../../../../../src/features/feed/impl/blocks/feed-blocks-api';
import type { FeedItem, FeedReply } from '../../../../../src/features/feed/impl/blocks/feed-blocks-view-model';
import { useFeedReply, type FeedReplyPort } from '../../../../../src/features/feed/impl/blocks/use-feed-blocks-reply';
import { RELEASE_BLOCK, RELEASE_KEY } from './feed-blocks-harness';

const operationKey = 'K'.repeat(43);
const parent = { messageId: 'first', author: 'Bob' };
const target = { ...RELEASE_BLOCK, conversationTitle: '项目群', conversationKind: 'group', canReply: true } as FeedItem;
const authored: FeedReply = {
  messageId: 'second',
  message: '同一正文',
  from: { id: 'user:alice', kind: 'user', displayName: 'Alice' },
  createdAtMs: 10,
  replyTo: { messageId: parent.messageId, authorName: parent.author, excerpt: '问题' },
};

function session() {
  const post = vi.fn<FeedReplyPort['post']>().mockResolvedValue({ status: 'unknown', operationKey });
  const port = { post };
  const replies = vi.fn<FeedBlocksApi['replies']>(async () =>
    ({ status: 'ok', value: { replies: [authored], nextCursor: null } }));
  const feed = { replies } as unknown as FeedBlocksApi;
  const open = (scope = 'owner/org') => {
    const hook = renderHook(() => useFeedReply({
      feed, post: port, toast: vi.fn(), notifyUnavailable: vi.fn(), onSent: vi.fn(), draftScope: scope,
    }));
    const api = () => hook.result.current;
    const composer = () => api().threads.get(RELEASE_KEY)?.composer;
    const show = async () => {
      act(() => api().toggle(RELEASE_BLOCK));
      await waitFor(() => expect(api().threads.get(RELEASE_KEY)?.status).toBe('ready'));
    };
    const type = (text: string) => act(() => api().setDraft(RELEASE_KEY, text));
    const start = async () => {
      await show();
      act(() => api().replyTo(RELEASE_KEY, parent));
      type(authored.message);
      act(() => api().submit(target));
      await waitFor(() => expect(composer()?.busy).toBe(false));
    };
    return { composer, api, start, type, show, close: hook.unmount };
  };
  return { post, replies, open };
}

afterEach(() => window.history.replaceState(null, ''));

describe('回复回执丢失后的同一笔发送', () => {
  it('reconciles an exact operation when reopened, never posts on read, and keeps keys out of history', async () => {
    const { open, post, replies } = session();
    const first = open();
    await first.start();
    expect(first.composer()?.draft).toBe(authored.message);
    expect(JSON.stringify(window.history.state)).not.toContain(operationKey);
    first.close();
    const unrelated = open('other/org');
    await unrelated.show();
    expect(unrelated.composer()?.draft).toBe('');
    expect(replies.mock.calls.at(-1)?.[0]).not.toHaveProperty('pendingOperationKey');
    unrelated.close();
    replies.mockImplementation(async (query: FeedRepliesQuery) => ({
      status: 'ok', value: {
        replies: [], nextCursor: 'next',
        ...(query.pendingOperationKey === operationKey ? { confirmedReply: authored } : {}),
      },
    }));
    const second = open();
    await second.show();
    expect(replies).toHaveBeenLastCalledWith(expect.objectContaining({ ...RELEASE_BLOCK, pendingOperationKey: operationKey }));
    expect(second.composer()).toMatchObject({ draft: '', replyTo: null, notice: null });
    expect(post).toHaveBeenCalledTimes(1);
    act(() => second.api().replyTo(RELEASE_KEY, parent));
    second.type(authored.message);
    act(() => second.api().submit(target));
    expect(post.mock.calls[1][1]?.retryKey).toBeUndefined();
    await waitFor(() => expect(second.composer()?.busy).toBe(false));
  });

  it('prevents a blind second send if navigation restores an uncertain draft without the in-memory key', async () => {
    const first = session();
    const old = first.open();
    await old.start();
    old.close();
    const restored = session();
    const page = restored.open();
    await page.show();
    expect(page.composer()).toMatchObject({ draft: authored.message, replyTo: parent, needsEdit: true });
    act(() => page.api().submit(target));
    expect(restored.post).not.toHaveBeenCalled();
    page.type('核对后编辑');
    restored.post.mockResolvedValue({ status: 'accepted' });
    act(() => page.api().submit(target));
    await waitFor(() => expect(page.composer()?.draft).toBe(''));
    expect(restored.post).toHaveBeenCalledTimes(1);
  });

  it('treats a changed parent as a fresh send, and rejects a second click in the same frame', async () => {
    const { post, open } = session();
    const page = open();
    await page.start();
    act(() => page.api().replyTo(RELEASE_KEY, null));
    post.mockResolvedValue({ status: 'accepted' });
    act(() => {
      page.api().submit(target);
      page.api().submit(target);
    });
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1][0].replyTo).toBe(RELEASE_BLOCK.blockId);
    expect(post.mock.calls[1][1]?.retryKey).toBeUndefined();
    await waitFor(() => expect(page.composer()?.draft).toBe(''));
  });

  it.each(['missing', 'different parent', 'different message'])('retains %s proof and retries only on user action', async (mode) => {
    const { open, post, replies } = session();
    const value: FeedRepliesPage = {
      replies: [authored], nextCursor: null,
      ...(mode === 'missing' ? {} : { confirmedReply: {
        ...authored, ...(mode === 'different parent' ? { replyTo: null } : { message: '别的正文' }),
      } }),
    };
    replies.mockResolvedValue({ status: 'ok', value });
    const page = open();
    await page.start();
    expect(page.composer()).toMatchObject({ draft: authored.message, replyTo: parent });
    expect(post).toHaveBeenCalledTimes(1);
    post.mockResolvedValue({ status: 'accepted' });
    act(() => page.api().submit(target));
    expect(post.mock.calls[1][1]?.retryKey).toBe(operationKey);
    await waitFor(() => expect(page.composer()?.draft).toBe(''));
    expect(post).toHaveBeenCalledTimes(2);
  });

  it('does not clear a changed draft on a late confirmation and does not reuse its old key', async () => {
    const { open, post, replies } = session();
    let release!: (answer: Awaited<ReturnType<FeedBlocksApi['replies']>>) => void;
    const next = new Promise<Awaited<ReturnType<FeedBlocksApi['replies']>>>((resolve) => { release = resolve; });
    replies.mockResolvedValueOnce({ status: 'ok', value: { replies: [], nextCursor: null } })
      .mockImplementationOnce(() => next);
    const page = open();
    await page.start();
    await waitFor(() => expect(replies).toHaveBeenCalledTimes(2));
    page.type('新草稿');
    await act(async () => {
      release({ status: 'ok', value: { replies: [authored], confirmedReply: authored, nextCursor: null } });
      await next;
    });
    expect(page.composer()?.draft).toBe('新草稿');
    post.mockResolvedValue({ status: 'accepted' });
    act(() => page.api().submit(target));
    expect(post.mock.calls[1][1]?.retryKey).toBeUndefined();
    await waitFor(() => expect(page.composer()?.draft).toBe(''));
  });
});

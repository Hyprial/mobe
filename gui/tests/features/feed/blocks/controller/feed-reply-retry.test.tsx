import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useFeedReply, type FeedReplyOutcome, type FeedReplyPort } from '../../../../../src/features/feed/impl/blocks/use-feed-blocks-reply';
import type { FeedBlocksApi } from '../../../../../src/features/feed/impl/blocks/feed-blocks-api';
import type { FeedItem } from '../../../../../src/features/feed/impl/blocks/feed-blocks-view-model';

const BLOCK = { conversationId: 'g.reply-test', blockId: 'recap-1' };
const ITEM: FeedItem = {
  ...BLOCK,
  ref: 'mobe://feed/g.reply-test/recap-1',
  conversationKind: 'group',
  conversationTitle: '测试群',
  org: null,
  author: { id: 'user:alice', kind: 'user', displayName: 'Alice' },
  message: '原动态',
  sourceMessage: null,
  tags: [],
  createdAtMs: 1,
  editedAtMs: null,
  publishedBy: { id: 'user:alice', kind: 'user', displayName: 'Alice' },
  publishedAtMs: 1,
  publishedVersionMs: 1,
  canReply: true,
  canUnpublish: false,
  likeCount: 0,
  liked: false,
  saved: false,
  replyCount: 0,
  unread: false,
};

function feed(): FeedBlocksApi {
  return {
    list: vi.fn(),
    get: vi.fn(),
    setLiked: vi.fn(),
    setSaved: vi.fn(),
    markRead: vi.fn(),
    status: vi.fn(),
    related: vi.fn(),
    resolveRef: vi.fn(),
    setPublished: vi.fn(),
    replies: vi.fn(async () => ({ status: 'ok' as const, value: { replies: [], nextCursor: null } })),
  };
}

function renderReply(port: FeedReplyPort, scope = 'reply-retry-test') {
  return renderHook(() => useFeedReply({
    feed: feed(),
    post: port,
    toast: vi.fn(),
    notifyUnavailable: vi.fn(),
    onSent: vi.fn(),
    draftScope: scope,
  }));
}

describe('feed reply retry identity', () => {
  beforeEach(() => sessionStorage.clear());
  it('keeps an in-flight draft locked across remount and ignores a late answer after retargeting', async () => {
    let resolve!: (outcome: FeedReplyOutcome) => void;
    const post = vi.fn<FeedReplyPort['post']>(() => new Promise<FeedReplyOutcome>(res => { resolve = res; }));
    const first = renderReply({ post });
    act(() => first.result.current.open(BLOCK, { messageId: 'parent-a', author: 'A' }));
    await waitFor(() => expect(first.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => first.result.current.setDraft('g.reply-test/recap-1', '原稿 A'));
    act(() => first.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledOnce());
    first.unmount();

    const second = renderReply({ post });
    act(() => second.result.current.open(BLOCK, { messageId: 'parent-a', author: 'A' }));
    await waitFor(() => expect(second.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer.busy).toBe(true);

    act(() => second.result.current.open(BLOCK, { messageId: 'parent-b', author: 'B' }));
    expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer).toMatchObject({
      replyTo: { messageId: 'parent-b', author: 'B' }, busy: false, notice: null,
    });
    resolve({ status: 'unknown', operationKey: 'z'.repeat(43), reason: 'dispatch-unknown', notice: 'unknown' });
    await waitFor(() => expect(post).toHaveBeenCalledOnce());
    await waitFor(() => expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer.busy).toBe(false));
    act(() => second.result.current.open(BLOCK, { messageId: 'parent-b', author: 'B' }));
    expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer).toMatchObject({
      replyTo: { messageId: 'parent-b', author: 'B' }, busy: false, notice: null, operationKey: null,
    });
  });

  it('blocks an unchanged draft after an unknown answer', async () => {
    const operationKey = 'k'.repeat(43);
    const post = vi.fn<FeedReplyPort['post']>()
      .mockResolvedValueOnce({ status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown' })
      .mockResolvedValueOnce({ status: 'accepted', operationKey, notice: 'ok' });
    const view = renderReply({ post });

    act(() => view.result.current.open(BLOCK, null));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => view.result.current.setDraft('g.reply-test/recap-1', '继续推进'));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.composer.notice).toBe('续写结果未知；请在对话中确认是否已发出。'));

    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post.mock.calls[0]?.[0]).not.toHaveProperty('operationKey');
    expect(view.result.current.threads.get('g.reply-test/recap-1')?.composer.notice).toBe('续写结果未知；请在对话中确认是否已发出。');
  });

  it('keeps the operation key pending after unknown until the draft changes', async () => {
    const operationKey = 's'.repeat(43);
    const post = vi.fn<FeedReplyPort['post']>()
      .mockResolvedValueOnce({ status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown' })
      .mockResolvedValueOnce({ status: 'not-started', reason: 'method-refused', code: 'DAEMON_UNAVAILABLE', notice: 'offline' })
      .mockResolvedValueOnce({ status: 'accepted', operationKey, notice: 'ok' });
    const view = renderReply({ post }, 'reply-retry-pending');

    act(() => view.result.current.open(BLOCK, null));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => view.result.current.setDraft('g.reply-test/recap-1', '继续推进'));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(view.result.current.threads.get('g.reply-test/recap-1')?.composer.operationKey).toBe(operationKey);
  });

  it('keeps the operation key when only the reply display name changes', async () => {
    const operationKey = 'd'.repeat(43);
    const post = vi.fn<FeedReplyPort['post']>()
      .mockResolvedValueOnce({ status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown' })
      .mockResolvedValueOnce({ status: 'accepted', operationKey, notice: 'ok' });
    const view = renderReply({ post }, 'reply-author-rename');

    act(() => view.result.current.open(BLOCK, { messageId: 'parent-a', author: '旧名称' }));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => view.result.current.setDraft('g.reply-test/recap-1', '继续推进'));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.composer.operationKey).toBe(operationKey));

    act(() => view.result.current.open(BLOCK, { messageId: 'parent-a', author: '新名称' }));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(view.result.current.threads.get('g.reply-test/recap-1')?.composer).toMatchObject({
      operationKey,
      notice: '续写结果未知；请在对话中确认是否已发出。',
    });
  });

  it('drops the old key when the draft changes after an unknown answer', async () => {
    const operationKey = 'k'.repeat(43);
    const post = vi.fn<FeedReplyPort['post']>()
      .mockResolvedValueOnce({ status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown' })
      .mockResolvedValue({ status: 'unknown', operationKey: 'n'.repeat(43), reason: 'dispatch-unknown', notice: 'unknown' });
    const view = renderReply({ post });

    act(() => view.result.current.open(BLOCK, null));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => view.result.current.setDraft('g.reply-test/recap-1', '原稿'));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.composer.notice).toBe('续写结果未知；请在对话中确认是否已发出。'));
    act(() => view.result.current.setDraft('g.reply-test/recap-1', '修改后的原稿'));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1]?.[0]).not.toHaveProperty('operationKey', operationKey);
  });

  it('keeps the key pending across hook unmount and remount without browser persistence', async () => {
    const operationKey = 'u'.repeat(43);
    const firstPost = vi.fn<FeedReplyPort['post']>().mockResolvedValue({
      status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown',
    });
    const first = renderReply({ post: firstPost });
    act(() => first.result.current.open(BLOCK, null));
    await waitFor(() => expect(first.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => first.result.current.setDraft('g.reply-test/recap-1', '跨页面重试'));
    act(() => first.result.current.submit(ITEM));
    await waitFor(() => expect(firstPost).toHaveBeenCalledOnce());
    first.unmount();

    const remountPost = vi.fn<FeedReplyPort['post']>().mockResolvedValue({ status: 'accepted', operationKey, notice: 'ok' });
    const remount = renderReply({ post: remountPost });
    act(() => remount.result.current.open(BLOCK, null));
    await waitFor(() => expect(remount.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => remount.result.current.submit(ITEM));
    await waitFor(() => expect(remountPost).not.toHaveBeenCalled());
    expect(remount.result.current.threads.get('g.reply-test/recap-1')?.composer).toMatchObject({
      operationKey, notice: '续写结果未知；请在对话中确认是否已发出。',
    });
  });

  it('settles an in-flight reply in a remounted hook', async () => {
    const operationKey = 'r'.repeat(43);
    let resolve!: (outcome: Awaited<ReturnType<FeedReplyPort['post']>>) => void;
    const firstPost = vi.fn<FeedReplyPort['post']>().mockImplementation(() => new Promise((finish) => { resolve = finish; }));
    const first = renderReply({ post: firstPost });
    act(() => first.result.current.open(BLOCK, null));
    await waitFor(() => expect(first.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => first.result.current.setDraft('g.reply-test/recap-1', '跨页结算'));
    act(() => first.result.current.submit(ITEM));
    await waitFor(() => expect(firstPost).toHaveBeenCalledOnce());
    first.unmount();

    const secondPost = vi.fn<FeedReplyPort['post']>();
    const second = renderReply({ post: secondPost });
    act(() => second.result.current.open(BLOCK, null));
    expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer.busy).toBe(true);
    resolve({ status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown' });
    await waitFor(() => expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer).toMatchObject({ busy: false, operationKey }));
    expect(second.result.current.threads.get('g.reply-test/recap-1')?.composer.notice).toBe('续写结果未知；请在对话中确认是否已发出。');
    expect(secondPost).not.toHaveBeenCalled();
  });

  it('clears the old key when opening a different parent reply', async () => {
    const operationKey = 'p'.repeat(43);
    const post = vi.fn<FeedReplyPort['post']>()
      .mockResolvedValueOnce({ status: 'unknown', operationKey, reason: 'dispatch-unknown', notice: 'unknown' })
      .mockResolvedValue({ status: 'unknown', operationKey: 'q'.repeat(43), reason: 'dispatch-unknown', notice: 'unknown' });
    const view = renderReply({ post });

    act(() => view.result.current.open(BLOCK, { messageId: 'parent-a', author: 'A' }));
    await waitFor(() => expect(view.result.current.threads.get('g.reply-test/recap-1')?.status).toBe('ready'));
    act(() => view.result.current.setDraft('g.reply-test/recap-1', '回复 A'));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledOnce());
    act(() => view.result.current.open(BLOCK, { messageId: 'parent-b', author: 'B' }));
    act(() => view.result.current.submit(ITEM));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    expect(post.mock.calls[1]?.[0]).not.toHaveProperty('operationKey', operationKey);
  });
});

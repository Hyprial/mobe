/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - Drives `useFeedBlocksController` over Contract Mock live-block examples: list, like/save, unpublish, share,
 *   replies, source navigation and dwell-based unified `feed.blocks.read({ items })`.
 */
import { act, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../../src/features/feed/impl/blocks/feed-blocks-outcomes';
import type { FeedBlocksApi } from '../../../../../src/features/feed/impl/blocks/feed-blocks-api';
import { feedBlockKey } from '../../../../../src/features/feed/impl/blocks/feed-blocks-filter';
import {
  DIRECT_BLOCK,
  DIRECT_KEY,
  GROUP_ID,
  RELEASE_BLOCK,
  RELEASE_KEY,
  RELEASE_REF,
  holdBack,
  renderFeed,
} from './feed-blocks-harness';

afterEach(() => vi.useRealTimers());

describe('the feed list', () => {
  it('shows the daemon’s live-block items and sends org only when an organisation is viewed', async () => {
    const view = await renderFeed();
    await view.settled();
    expect(view.current().model.status).toBe('ready');
    expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY, RELEASE_KEY]);
    expect(view.calls.find((call) => call.method === 'feed.blocks.list')?.params).toEqual({ list: 'all', limit: 20 });

    view.rerender({ viewedOrg: 'group-mobe-dev' });
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'feed.blocks.list')).toHaveLength(2));
    const params = view.calls.filter((call) => call.method === 'feed.blocks.list')[1].params as Record<string, unknown>;
    expect(params).toEqual({ list: 'all', limit: 20, org: 'group-mobe-dev' });
    expect(params).not.toHaveProperty('orgId');
  });

  it('says the organisation’s space is not ready, with no cards and no retry wording', async () => {
    const view = await renderFeed({ selection: { scenario: 'error' } });
    await view.settled();
    expect(view.current().model).toMatchObject({ status: 'unavailable', errorText: FEED_COPY.notJoined, cards: [] });
  });

  it('reports a refused list once and sends nothing', async () => {
    const view = await renderFeed({ without: ['feed.blocks.list'] });
    await view.settled();
    expect(view.current().model.status).toBe('unavailable');
    expect(view.effects.notifyUnavailable).toHaveBeenCalledWith('动态', expect.objectContaining({ code: 'METHOD_NOT_FOUND' }));
    expect(view.calls.some((call) => call.method === 'feed.blocks.list')).toBe(false);
  });

  it('never draws the previous list’s cards under a newly chosen list', async () => {
    const view = await renderFeed();
    await view.settled();
    view.renders.length = 0;
    view.rerender({ route: { filter: { kind: 'liked' } } });
    await view.settled();
    const liked = view.renders.filter((model) => model.header.list === 'liked').map((model) => model.cards.map((card) => card.blockKey));
    expect(liked.length).toBeGreaterThan(0);
    for (const ids of liked) expect([[], [RELEASE_KEY]]).toContainEqual(ids);
  });

  it('offers no control and shows nothing loaded without a feed port', async () => {
    const view = await renderFeed({}, { feed: undefined });
    expect(view.current().model.status).toBe('unavailable');
    expect(view.current().actions).toEqual({});
  });
});

describe('like, save and unpublish', () => {
  it('shows the daemon’s accepted like answer keyed by (conversationId, blockId)', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(DIRECT_KEY));
    expect(view.current().model.cards.find((card) => card.blockKey === DIRECT_KEY)?.pending.like).toBe(true);
    await waitFor(() => expect(view.current().model.cards.find((card) => card.blockKey === DIRECT_KEY)?.liked).toBe(true));
    expect(view.calls.find((call) => call.method === 'feed.blocks.like.set')?.params).toEqual({
      conversationId: DIRECT_BLOCK.conversationId,
      blockId: DIRECT_BLOCK.blockId,
      liked: true,
    });
  });

  it('reads the live block again after an unknown like answer and never resends', async () => {
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({ ...api, setLiked: async () => ({ status: 'unknown' }) }),
    });
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(DIRECT_KEY));
    await waitFor(() => expect(view.calls.some((call) => call.method === 'feed.blocks.get')).toBe(true));
    expect(view.calls.some((call) => call.method === 'feed.blocks.like.set')).toBe(false);
    expect(view.effects.toast).toHaveBeenCalledTimes(1);
    expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unknownWriteRead);
  });

  it('reports that the current state could not be reread after an unknown like answer', async () => {
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        setLiked: async () => ({ status: 'unknown' }),
        get: async () => ({ status: 'error', code: 'DAEMON_UNAVAILABLE' }),
      }),
    });
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(DIRECT_KEY));
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unknownWriteReadFailed));
    expect(view.calls.some((call) => call.method === 'feed.blocks.like.set')).toBe(false);
    expect(view.effects.toast).toHaveBeenCalledTimes(1);
  });

  it('removes the card and reports a reread state when the block is gone after an unknown unpublish answer', async () => {
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        setPublished: async () => ({ status: 'unknown' }),
        get: async () => ({ status: 'error', code: 'BLOCK_NOT_FOUND' }),
      }),
    });
    await view.settled();
    const key = view.current().model.cards.find((card) => card.canUnpublish)?.blockKey;
    expect(key).toBeDefined();
    act(() => view.current().actions.onUnpublish?.(key!));
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unknownWriteRead));
    expect(view.current().model.cards.some((card) => card.blockKey === key)).toBe(false);
    expect(view.effects.toast).toHaveBeenCalledTimes(1);
  });

  it('removes the unliked card from 我赞过的 and shows the filtered empty state once none is left', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'liked' } } });
    await view.settled();
    expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([RELEASE_KEY]);
    act(() => view.current().actions.onToggleLike?.(RELEASE_KEY));
    await waitFor(() => expect(view.current().model.status).toBe('empty'));
    expect(view.current().model).toMatchObject({ cards: [], header: { filtered: true } });
  });

  it('refreshes feed status after an unknown unpublish answer', async () => {
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({ ...api, setPublished: async () => ({ status: 'unknown' }) }),
    });
    await view.settled();
    act(() => view.current().actions.onUnpublish?.(RELEASE_KEY));
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unknownWriteRead));
    expect(view.calls.some((call) => call.method === 'feed.blocks.status')).toBe(true);
  });

  it('unpublishes a live block via feed.blocks.publish(false) and removes the card immediately', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onUnpublish?.(RELEASE_KEY));
    await waitFor(() => expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY]));
    expect(view.calls.find((call) => call.method === 'feed.blocks.publish')?.params).toEqual({
      conversationId: RELEASE_BLOCK.conversationId,
      blockId: RELEASE_BLOCK.blockId,
      published: false,
      expectedPublishedAtMs: 1790000365000,
      expectedPublishedVersionMs: 1790000365000,
    });
    expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unpublished);
  });

  it.each(['error', 'unknown'] as const)('still tells the user about an %s like answer after the filter changes', async (status) => {
    const held = holdBack();
    const answer = status === 'unknown' ? { status } : { status, code: 'DAEMON_UNAVAILABLE' };
    const view = await renderFeed(
      { wrap: (api): FeedBlocksApi => ({ ...api, setLiked: async () => { await held.gate; return answer as never; } }) },
      { route: { filter: { kind: 'liked' } } },
    );
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(RELEASE_KEY));
    view.rerender({ route: {} });
    await waitFor(() => expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY, RELEASE_KEY]));
    await held.open();
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledTimes(1));
    expect(view.effects.toast).toHaveBeenCalledWith(status === 'unknown' ? FEED_COPY.unknownWriteReadFailed : FEED_COPY.writeFailed);
    expect(view.calls.some((call) => call.method === 'feed.blocks.get')).toBe(false);
  });

  it('keeps the unknown like answer when the list refreshes itself meanwhile', async () => {
    const held = holdBack();
    let recovered = 0;
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        setLiked: async () => { await held.gate; return { status: 'unknown' }; },
        recover: async (params) => {
          recovered += 1;
          const page = await api.recover!(params);
          return page.status === 'ok' && recovered === 1
            ? { ...page, value: { ...page.value, state: 'syncing' as const } } : page;
        },
      }),
    }, { draftOwner: 'first' });
    await waitFor(() => expect(view.current().model.cards.length).toBeGreaterThan(0));
    const target = view.current().model.cards[0]!.blockKey;
    act(() => view.current().actions.onToggleLike?.(target));
    await waitFor(() => expect(recovered).toBeGreaterThan(1), { timeout: 3000 });
    await waitFor(() => expect(view.current().model.recovery).not.toBe('syncing'));
    await held.open();
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unknownWriteRead));
  });

  it('does not let a delayed unpublish answer remove a newer publication version', async () => {
    const held = holdBack();
    let refresh = false;
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        list: async (params) => {
          const outcome = await api.list(params);
          if (!refresh || outcome.status !== 'ok') return outcome;
          return {
            ...outcome,
            value: {
              ...outcome.value,
              items: outcome.value.items.map((item) => (
                feedBlockKey(item) === RELEASE_KEY
                  ? { ...item, publishedAtMs: item.publishedAtMs + 1, publishedVersionMs: item.publishedVersionMs + 1 }
                  : item
              )),
            },
          };
        },
        setPublished: async (params) => {
          await held.gate;
          return api.setPublished(params);
        },
      }),
    });
    await view.settled();
    act(() => view.current().actions.onUnpublish?.(RELEASE_KEY));
    refresh = true;
    view.rerender({ route: { filter: { kind: 'liked' } } });
    await view.settled();
    view.rerender({ route: {} });
    await view.settled();
    expect(view.current().model.cards.some((card) => card.blockKey === RELEASE_KEY)).toBe(true);
    await held.open();
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.writeFailed));
    expect(view.current().model.cards.some((card) => card.blockKey === RELEASE_KEY)).toBe(true);
  });

  it('removes an accepted unpublish after the list refreshes itself meanwhile', async () => {
    const held = holdBack();
    let recovered = 0;
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        setPublished: async (params) => { await held.gate; return api.setPublished(params); },
        recover: async (params) => {
          recovered += 1;
          const page = await api.recover!(params);
          return page.status === 'ok' && recovered === 1
            ? { ...page, value: { ...page.value, state: 'syncing' as const } } : page;
        },
      }),
    }, { draftOwner: 'first' });
    await waitFor(() => expect(view.current().model.cards.length).toBeGreaterThan(0));
    act(() => view.current().actions.onUnpublish?.(RELEASE_KEY));
    await waitFor(() => expect(recovered).toBeGreaterThan(1), { timeout: 3000 });
    await waitFor(() => expect(view.current().model.recovery).not.toBe('syncing'));
    await held.open();
    await waitFor(() => expect(view.current().model.cards.some((card) => card.blockKey === RELEASE_KEY)).toBe(false));
    expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unpublished);
  });

  it('does not let an older recover response resurrect a block withdrawn locally', async () => {
    const held = holdBack();
    let recovered = 0;
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        recover: async (params) => {
          recovered += 1;
          const page = await api.recover!(params);
          if (page.status === 'ok' && recovered === 1) {
            return { ...page, value: { ...page.value, state: 'syncing' as const } };
          }
          if (recovered === 2) await held.gate;
          return page;
        },
      }),
    }, { draftOwner: 'first' });
    await waitFor(() => expect(recovered).toBe(2), { timeout: 3000 });
    expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY, RELEASE_KEY]);

    act(() => view.current().actions.onUnpublish?.(RELEASE_KEY));
    await waitFor(() => expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY]));
    await held.open();

    await waitFor(() => expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY]));
    expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.unpublished);
  });

  it('shows a block again when it is republished after a local withdrawal', async () => {
    const held = holdBack();
    let recovered = 0;
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({
        ...api,
        recover: async (params) => {
          recovered += 1;
          const page = await api.recover!(params);
          if (page.status === 'ok' && recovered === 1) {
            return { ...page, value: { ...page.value, state: 'syncing' as const } };
          }
          if (recovered === 2) await held.gate;
          if (page.status !== 'ok') return page;
          return {
            ...page,
            value: {
              ...page.value,
              items: page.value.items.map((item) => (
                feedBlockKey(item) === RELEASE_KEY ? { ...item, publishedAtMs: item.publishedAtMs + 1 } : item
              )),
              state: 'complete' as const,
            },
          };
        },
      }),
    }, { draftOwner: 'first' });
    await waitFor(() => expect(recovered).toBe(1), { timeout: 3000 });
    act(() => view.current().actions.onUnpublish?.(RELEASE_KEY));
    await waitFor(() => expect(view.current().model.cards.some((card) => card.blockKey === RELEASE_KEY)).toBe(false));
    await waitFor(() => expect(recovered).toBe(2), { timeout: 3000 });
    await held.open();
    await waitFor(() => expect(view.current().model.cards.some((card) => card.blockKey === RELEASE_KEY)).toBe(true));
  });

  it('refreshes the unread count when a read is accepted after the filter changes', async () => {
    const held = holdBack();
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({ ...api, markRead: async (items) => { await held.gate; return api.markRead(items); } }),
    });
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onCardVisible?.(DIRECT_KEY, true));
    act(() => { vi.advanceTimersByTime(1200); });
    vi.useRealTimers();
    view.rerender({ route: { filter: { kind: 'liked' } } });
    await waitFor(() => expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([RELEASE_KEY]));
    const before = view.calls.filter((call) => call.method === 'feed.blocks.status').length;
    await held.open();
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'feed.blocks.status').length).toBeGreaterThan(before));
  });

  it('keeps an item in 全部 when an unlike sent from 我赞过的 answers after switching back', async () => {
    const held = holdBack();
    const view = await renderFeed(
      { wrap: (api): FeedBlocksApi => ({ ...api, setLiked: async (block, liked) => { await held.gate; return api.setLiked(block, liked); } }) },
      { route: { filter: { kind: 'liked' } } },
    );
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(RELEASE_KEY));
    view.rerender({ route: {} });
    await waitFor(() => expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY, RELEASE_KEY]));
    await held.open();
    await waitFor(() => expect(view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.liked).toBe(false));
    expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([DIRECT_KEY, RELEASE_KEY]);
  });
});

describe('加载更多', () => {
  const paged = (nextPage: (api: FeedBlocksApi) => ReturnType<FeedBlocksApi['list']>) => (api: FeedBlocksApi): FeedBlocksApi => ({
    ...api,
    list: async (params) => {
      if (params.cursor !== undefined) return nextPage(api);
      const outcome = await api.list(params);
      return outcome.status === 'ok' && params.list === 'all' && params.tag === undefined
        ? { ...outcome, value: { ...outcome.value, nextCursor: 'c.next' } }
        : outcome;
    },
  });

  it('drops a page answered after another list was chosen', async () => {
    const held = holdBack();
    const view = await renderFeed({ wrap: paged(async (api) => { await held.gate; return api.list({ list: 'all', limit: 20 }); }) });
    await view.settled();
    act(() => view.current().actions.onLoadMore?.());
    view.rerender({ route: { filter: { kind: 'liked' } } });
    await view.settled();
    await held.open();
    expect(view.current().model.cards.map((card) => card.blockKey)).toEqual([RELEASE_KEY]);
    expect(view.current().model).toMatchObject({ status: 'ready', hasMore: false, loadingMore: false });
  });

  it('says loading failed when the next page fails', async () => {
    const view = await renderFeed({ wrap: paged(async () => ({ status: 'error', code: 'DAEMON_UNAVAILABLE' })) });
    await view.settled();
    act(() => view.current().actions.onLoadMore?.());
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.loadFailed));
    expect(view.current().model).toMatchObject({ status: 'ready', loadingMore: false, hasMore: true });
  });
});

describe('sharing and source links', () => {
  it('copies the live-block mobe://feed reference and opens dialog when clipboard refuses', async () => {
    const writeText = vi.fn(async () => {});
    const view = await renderFeed({}, { clipboard: { writeText } });
    await view.settled();
    act(() => view.current().actions.onShare?.(RELEASE_KEY));
    await waitFor(() => expect(view.current().model.copiedBlockKey).toBe(RELEASE_KEY));
    expect(writeText).toHaveBeenCalledWith(RELEASE_REF);

    const denied = await renderFeed({}, { clipboard: { writeText: vi.fn(async () => { throw new Error('denied'); }) } });
    await denied.settled();
    act(() => denied.current().actions.onShare?.(RELEASE_KEY));
    await waitFor(() => expect(denied.current().model.shareDialog).toEqual({ blockKey: RELEASE_KEY, link: RELEASE_REF }));
  });

  it('opens the source conversation directly at the live block', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onOpenSource?.(RELEASE_KEY));
    expect(view.effects.navigate).toHaveBeenCalledWith({
      page: 'chat',
      conversationId: RELEASE_BLOCK.conversationId,
      focusMessageId: RELEASE_BLOCK.blockId,
      orgId: 'group-mobe-dev',
    });
  });

  it('keeps a direct source without an organisation unscoped', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onOpenSource?.(DIRECT_KEY));
    expect(view.effects.navigate).toHaveBeenCalledWith({
      page: 'chat', conversationId: DIRECT_BLOCK.conversationId, focusMessageId: DIRECT_BLOCK.blockId,
    });
  });

  it('marks liked/saved cards as links and opens the live block in the full feed', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'saved' } } });
    await view.settled();
    expect(view.current().model.cards.every((card) => card.asLink)).toBe(true);
    act(() => view.current().actions.onOpenBlock?.(DIRECT_KEY));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', block: DIRECT_BLOCK });
  });
});

describe('replies and unified read', () => {
  it('opens replies by (conversationId, blockId) and posts a continuation quoting the live blockId', async () => {
    const view = await renderFeed({ withReply: true });
    await view.settled();
    act(() => view.current().actions.onToggleReplies?.(RELEASE_KEY));
    await waitFor(() => expect(view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.replies?.status).toBe('ready'));
    const replies = () => view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.replies;
    expect(replies()?.items.length).toBeGreaterThan(0);

    act(() => view.current().actions.onDraftChange?.(RELEASE_KEY, '继续推进'));
    act(() => view.current().actions.onSubmitReply?.(RELEASE_KEY));
    await waitFor(() => expect(view.calls.some((call) => call.method === 'conversations.post')).toBe(true));
    expect(view.calls.find((call) => call.method === 'conversations.post')?.params).toMatchObject({
      conversationId: GROUP_ID,
      message: '继续推进',
      replyTo: RELEASE_BLOCK.blockId,
      feedBlockId: RELEASE_BLOCK.blockId,
    });
  });

  it('keeps the feed root distinct from the nested message being quoted', async () => {
    const view = await renderFeed({ withReply: true });
    await view.settled();
    act(() => view.current().actions.onToggleReplies?.(RELEASE_KEY));
    const replies = () => view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.replies;
    await waitFor(() => expect(replies()?.status).toBe('ready'));
    const item = replies()!.items[0];
    act(() => view.current().actions.onReplyTo?.(RELEASE_KEY, { messageId: item.messageId, author: item.author }));
    act(() => view.current().actions.onDraftChange?.(RELEASE_KEY, '继续'));
    act(() => view.current().actions.onSubmitReply?.(RELEASE_KEY));
    await waitFor(() => expect(view.calls.find(call => call.method === 'conversations.post')?.params).toMatchObject({
      replyTo: item.messageId,
      feedBlockId: RELEASE_BLOCK.blockId,
    }));
    expect(item.messageId).not.toBe(RELEASE_BLOCK.blockId);
  });

  it('shows no composer for a direct source and not-member message when canReply is false', async () => {
    const view = await renderFeed({
      withReply: true,
      wrap: (api): FeedBlocksApi => ({
        ...api,
        list: async (params) => {
          const outcome = await api.list(params);
          if (outcome.status !== 'ok') return outcome;
          return { ...outcome, value: { ...outcome.value, items: outcome.value.items.map((item) => ({ ...item, canReply: false })) } };
        },
      }),
    });
    await view.settled();
    act(() => view.current().actions.onToggleReplies?.(RELEASE_KEY));
    act(() => view.current().actions.onToggleReplies?.(DIRECT_KEY));
    expect(view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.replies?.composer).toEqual({ mode: 'not-member' });
    expect(view.current().model.cards.find((card) => card.blockKey === DIRECT_KEY)?.replies?.composer).toBeNull();
  });

  it('rereads and refreshes status after an unknown block-read answer', async () => {
    const view = await renderFeed({
      wrap: (api): FeedBlocksApi => ({ ...api, markRead: async () => ({ status: 'unknown' }) }),
    });
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onCardVisible?.(DIRECT_KEY, true));
    act(() => { vi.advanceTimersByTime(1200); });
    vi.useRealTimers();
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'feed.blocks.get')).toHaveLength(1));
    expect(view.calls.some((call) => call.method === 'feed.blocks.status')).toBe(true);
    expect(view.effects.toast).not.toHaveBeenCalled();
  });

  it('reloads the related list silently after an unknown related-read answer', async () => {
    const view = await renderFeed(
      { wrap: (api): FeedBlocksApi => ({ ...api, markRead: async () => ({ status: 'unknown' }) }) },
      { route: { filter: { kind: 'related' } } },
    );
    await view.settled();
    const eventId = view.current().model.related[0]?.eventId;
    expect(eventId).toBeDefined();
    const before = view.calls.filter((call) => call.method === 'feed.blocks.related.list').length;
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onRelatedVisible?.(eventId!, true));
    act(() => { vi.advanceTimersByTime(1200); });
    vi.useRealTimers();
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'feed.blocks.related.list').length).toBeGreaterThan(before));
    expect(view.calls.some((call) => call.method === 'feed.blocks.get')).toBe(false);
    expect(view.effects.toast).not.toHaveBeenCalled();
  });

  it('refreshes shown related events after an unknown read without changing the list', async () => {
    let firstPage = true;
    let pageTwo: string | undefined;
    const view = await renderFeed(
      {
        wrap: (api): FeedBlocksApi => ({
          ...api,
          related: async (params) => {
            const outcome = await api.related(params);
            if (outcome.status !== 'ok') return outcome;
            if (params.cursor !== undefined) {
              const extra = outcome.value.items.slice(0, 2).map((item, index) => ({
                ...item,
                eventId: `page-two-${index}`,
                messageId: `page-two-message-${index}`,
              }));
              pageTwo = extra[0]?.eventId;
              return { ...outcome, value: { items: extra, nextCursor: 'page-three' } };
            }
            if (firstPage) {
              firstPage = false;
              return {
                ...outcome,
                value: {
                  items: outcome.value.items.map((item) => ({ ...item, unread: true })),
                  nextCursor: 'page-two',
                },
              };
            }
            return {
              ...outcome,
              value: {
                items: outcome.value.items.slice(1, 2).flatMap((item) => [
                  { ...item, eventId: 'arrived-meanwhile', messageId: 'arrived-meanwhile' },
                  { ...item, unread: false },
                ]),
                nextCursor: null,
              },
            };
          },
          markRead: async () => ({ status: 'unknown' }),
        }),
      },
      { route: { filter: { kind: 'related' } } },
    );
    await view.settled();
    act(() => view.current().actions.onLoadMore?.());
    await waitFor(() => expect(pageTwo).toBeDefined());
    await waitFor(() => expect(view.current().model.related.some((item) => item.eventId === pageTwo)).toBe(true));
    const eventId = pageTwo!;
    const shown = view.current().model.related.map((item) => item.eventId);
    expect(view.current().model.related[1]?.unread).toBe(true);
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onRelatedVisible?.(eventId, true));
    act(() => { vi.advanceTimersByTime(1200); });
    vi.useRealTimers();
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'feed.blocks.related.list').length).toBeGreaterThan(2));
    await waitFor(() => expect(view.current().model.related[1]?.unread).toBe(false));
    expect(view.current().model.related.map((item) => item.eventId)).toEqual(shown);
    expect(view.current().model.hasMore).toBe(true);
  });

  it('clears an unread live block via unified feed.blocks.read({ items }) after 1200 ms focused dwell', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onCardVisible?.(DIRECT_KEY, true));
    act(() => { vi.advanceTimersByTime(1199); });
    expect(view.calls.some((call) => call.method === 'feed.blocks.read')).toBe(false);
    act(() => { vi.advanceTimersByTime(1); });
    vi.useRealTimers();
    await waitFor(() => expect(view.calls.find((call) => call.method === 'feed.blocks.read')?.params).toEqual({
      items: [DIRECT_BLOCK],
    }));
  });

  it('clears nothing while a popover is open or for an already read block', async () => {
    const open = await renderFeed({}, { popoverOpen: true });
    await open.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => open.current().actions.onCardVisible?.(DIRECT_KEY, true));
    act(() => { vi.advanceTimersByTime(5000); });
    vi.useRealTimers();
    expect(open.calls.some((call) => call.method === 'feed.blocks.read')).toBe(false);

    const read = await renderFeed();
    await read.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => read.current().actions.onCardVisible?.(RELEASE_KEY, true));
    act(() => { vi.advanceTimersByTime(5000); });
    vi.useRealTimers();
    expect(read.calls.some((call) => call.method === 'feed.blocks.read')).toBe(false);
  });
});

it('hides a stopped group from the feed even during an uncertain confirmation, preserving direct cards', async () => {
  const view = await renderFeed();
  await view.settled();
  act(() => view.current().actions.onShare?.(RELEASE_KEY));
  expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
  view.rerender({ restrictedGroups: [GROUP_ID] });
  expect(view.current().model.shareDialog).toBeNull();
  await view.settled();
  expect(view.current().model.cards.map(card => card.blockKey)).toEqual([DIRECT_KEY]);
  act(() => view.current().actions.onOpenSource?.(RELEASE_KEY));
  expect(view.effects.navigate).not.toHaveBeenCalled();
  view.rerender({ restrictedGroups: [] });
  await view.settled();
  expect(view.current().model.cards.map(card => card.blockKey)).toEqual([DIRECT_KEY, RELEASE_KEY]);
  expect(view.current().model.shareDialog).toBeNull();
});

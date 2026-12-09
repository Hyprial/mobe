/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §6 feed-controller): the list, the like and save answers,
 * sharing, replies and unread clearing as the controller produces them over the Contract Mock.
 */
import { act, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../src/features/feed';
import type { FeedApi } from '../../../../src/features/feed/impl/daemon-api/feed-api';
import { DESIGN, DESIGN_NEXT, RELEASE, RELEASE_REF, renderFeed } from './feed-harness';

afterEach(() => vi.useRealTimers());

describe('the feed list', () => {
  it('shows the daemon’s posts and sends org only when an organisation is viewed', async () => {
    const view = await renderFeed();
    await view.settled();
    expect(view.current().model.status).toBe('ready');
    expect(view.current().model.cards.map((card) => card.postId)).toEqual([DESIGN_NEXT, RELEASE, DESIGN]);
    expect(view.calls.find((call) => call.method === 'feed.list')?.params).toEqual({ list: 'all', limit: 20 });

    view.rerender({ viewedOrg: 'group-mobe-dev' });
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'feed.list')).toHaveLength(2));
    const params = view.calls.filter((call) => call.method === 'feed.list')[1].params as Record<string, unknown>;
    expect(params).toEqual({ list: 'all', limit: 20, org: 'group-mobe-dev' });
    expect(params).not.toHaveProperty('orgId');
  });

  it('says the organisation’s space is not ready, with no cards and no retry wording', async () => {
    const view = await renderFeed({ selection: { scenario: 'error' } });
    await view.settled();
    expect(view.current().model).toMatchObject({ status: 'unavailable', errorText: FEED_COPY.notJoined, cards: [] });
  });

  it('reports a refused list once and sends nothing', async () => {
    const view = await renderFeed({ without: ['feed.list'] });
    await view.settled();
    expect(view.current().model.status).toBe('unavailable');
    expect(view.effects.notifyUnavailable).toHaveBeenCalledWith('动态', expect.objectContaining({ code: 'METHOD_NOT_FOUND' }));
    expect(view.calls.some((call) => call.method === 'feed.list')).toBe(false);
  });

  it('never draws the previous list’s cards under a newly chosen list', async () => {
    const view = await renderFeed();
    await view.settled();
    expect(view.current().model.cards.map((card) => card.postId)).toEqual([DESIGN_NEXT, RELEASE, DESIGN]);
    view.renders.length = 0;
    view.rerender({ route: { filter: { kind: 'liked' } } });
    await view.settled();
    const liked = view.renders.filter((model) => model.header.list === 'liked').map((model) => model.cards.map((card) => card.postId));
    expect(liked.length).toBeGreaterThan(0);
    for (const ids of liked) expect([[], [RELEASE]]).toContainEqual(ids);
  });

  it('offers no control and shows nothing loaded without a feed port', async () => {
    const view = await renderFeed({}, { feed: undefined });
    expect(view.current().model.status).toBe('unavailable');
    expect(view.current().actions).toEqual({});
  });
});

describe('like and save', () => {
  it('shows the daemon’s accepted answer', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(DESIGN));
    expect(view.current().model.cards.find((card) => card.postId === DESIGN)?.pending.like).toBe(true);
    await waitFor(() => expect(view.current().model.cards.find((card) => card.postId === DESIGN)?.liked).toBe(true));
    expect(view.current().model.cards.find((card) => card.postId === DESIGN)?.pending.like).toBe(false);
  });

  it('reads the post again and says so when the daemon refuses', async () => {
    const view = await renderFeed({ selection: { scenario: 'success', cases: { 'feed.like.set': 'unknown-post' } } });
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(RELEASE));
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.writeFailed));
    await waitFor(() => expect(view.calls.some((call) => call.method === 'feed.get' && (call.params as { postId: string }).postId === RELEASE)).toBe(true));
    expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.liked).toBe(true);
    expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.pending.like).toBe(false);
  });

  it('reads the post again after an unknown answer and never resends', async () => {
    const view = await renderFeed({
      wrap: (api): FeedApi => ({ ...api, setLiked: async () => ({ status: 'unknown' }) }),
    });
    await view.settled();
    act(() => view.current().actions.onToggleLike?.(DESIGN));
    await waitFor(() => expect(view.calls.some((call) => call.method === 'feed.get')).toBe(true));
    expect(view.calls.some((call) => call.method === 'feed.like.set')).toBe(false);
    expect(view.current().model.cards.find((card) => card.postId === DESIGN)?.liked).toBe(false);
  });

  it('removes only the unliked card from 我赞过的', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'liked' } } });
    await view.settled();
    expect(view.current().model.cards.map((card) => card.postId)).toEqual([RELEASE]);
    act(() => view.current().actions.onToggleLike?.(RELEASE));
    await waitFor(() => expect(view.current().model.cards).toEqual([]));
  });
});

describe('sharing', () => {
  it('copies the post’s mobe:// reference as is and says so beside the button', async () => {
    const writeText = vi.fn(async () => {});
    const view = await renderFeed({}, { clipboard: { writeText } });
    await view.settled();
    act(() => view.current().actions.onShare?.(RELEASE));
    await waitFor(() => expect(view.current().model.copiedPostId).toBe(RELEASE));
    expect(writeText).toHaveBeenCalledWith(RELEASE_REF);
    expect(view.current().model.shareDialog).toBeNull();
    expect(view.calls.filter((call) => call.method !== 'feed.list')).toEqual([]);
  });

  it('opens the full-link dialog when the clipboard refuses', async () => {
    const writeText = vi.fn(async () => { throw new Error('denied'); });
    const view = await renderFeed({}, { clipboard: { writeText } });
    await view.settled();
    act(() => view.current().actions.onShare?.(RELEASE));
    await waitFor(() => expect(view.current().model.shareDialog).toEqual({ postId: RELEASE, link: RELEASE_REF }));
    act(() => view.current().actions.onCloseShare?.());
    expect(view.current().model.shareDialog).toBeNull();
  });
});

describe('card actions', () => {
  it('opens the source conversation at the recap, and only for an openable source', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onOpenSource?.(DESIGN));
    expect(view.effects.navigate).not.toHaveBeenCalled();
    act(() => view.current().actions.onOpenSource?.(RELEASE));
    expect(view.effects.navigate).toHaveBeenCalledWith(expect.objectContaining({ page: 'chat', focusMessageId: expect.any(String) }));
  });

  it('marks the liked and saved lists’ cards as links, and opens the post in the full list', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'saved' } } });
    await view.settled();
    expect(view.current().model.cards.every((card) => card.asLink)).toBe(true);
    act(() => view.current().actions.onOpenPost?.(DESIGN));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', postId: DESIGN });
  });
});

describe('replies', () => {
  it('opens the replies, keeps a blank draft unsent and sends a draft to the source group', async () => {
    const view = await renderFeed({ withReply: true });
    await view.settled();
    act(() => view.current().actions.onToggleReplies?.(RELEASE));
    await waitFor(() => expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.replies?.status).toBe('ready'));
    const replies = () => view.current().model.cards.find((card) => card.postId === RELEASE)?.replies;
    expect(replies()?.items.length).toBeGreaterThan(0);
    expect(replies()?.composer).toMatchObject({ mode: 'open', draft: '' });

    act(() => view.current().actions.onDraftChange?.(RELEASE, '   '));
    act(() => view.current().actions.onSubmitReply?.(RELEASE));
    expect(view.calls.some((call) => call.method === 'conversations.post')).toBe(false);
    expect(replies()?.composer).toMatchObject({ mode: 'open', draft: '   ', busy: false });

    act(() => view.current().actions.onDraftChange?.(RELEASE, '继续推进'));
    act(() => view.current().actions.onSubmitReply?.(RELEASE));
    await waitFor(() => expect(view.calls.some((call) => call.method === 'conversations.post')).toBe(true));
    const sent = view.calls.find((call) => call.method === 'conversations.post')?.params as Record<string, unknown>;
    expect(sent).toMatchObject({ message: '继续推进', replyTo: expect.any(String) });
    await waitFor(() => expect(replies()?.composer).toMatchObject({ busy: false }));
  });

  it('shows no composer for a direct source and none without the group-post capability', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => view.current().actions.onToggleReplies?.(RELEASE));
    act(() => view.current().actions.onToggleReplies?.(DESIGN));
    await waitFor(() => expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.replies?.status).not.toBe('loading'));
    expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.replies?.composer).toBeNull();
    expect(view.current().model.cards.find((card) => card.postId === DESIGN)?.replies?.composer).toBeNull();
    expect(view.current().actions.onSubmitReply).toBeUndefined();
  });

  it('tells a former member only members may continue (no example has a group the user left, so the list is wrapped)', async () => {
    const view = await renderFeed({
      withReply: true,
      wrap: (api): FeedApi => ({
        ...api,
        list: async (params) => {
          const outcome = await api.list(params);
          if (outcome.status !== 'ok') return outcome;
          return { ...outcome, value: { ...outcome.value, posts: outcome.value.posts.map((post) => ({ ...post, source: { ...post.source, canReply: false } })) } };
        },
      }),
    });
    await view.settled();
    act(() => view.current().actions.onToggleReplies?.(RELEASE));
    expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.replies?.composer).toEqual({ mode: 'not-member' });
  });
});

describe('unread', () => {
  it('clears a post only after it stayed fully visible for 1200 ms with the window focused', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onCardVisible?.(DESIGN_NEXT, true));
    act(() => { vi.advanceTimersByTime(1199); });
    expect(view.calls.some((call) => call.method === 'feed.read')).toBe(false);
    act(() => { vi.advanceTimersByTime(1); });
    vi.useRealTimers();
    await waitFor(() => expect(view.calls.find((call) => call.method === 'feed.read')?.params).toEqual({ postIds: [DESIGN_NEXT] }));
  });

  it('clears nothing while a popover is open', async () => {
    const view = await renderFeed({}, { popoverOpen: true });
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onCardVisible?.(DESIGN_NEXT, true));
    act(() => { vi.advanceTimersByTime(5000); });
    vi.useRealTimers();
    expect(view.calls.some((call) => call.method === 'feed.read')).toBe(false);
  });

  it('clears nothing for an already read post or for opening the page alone', async () => {
    const view = await renderFeed();
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onCardVisible?.(RELEASE, true));
    act(() => { vi.advanceTimersByTime(5000); });
    vi.useRealTimers();
    expect(view.calls.some((call) => call.method === 'feed.read')).toBe(false);
  });
});

/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §6 feed-related, feed-controller landing): 「与我有关」, focus
 * and the landing of a shared mobe:// reference, over the Contract Mock's examples.
 */
import { act, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../src/features/feed';
import { FEED_TARGET_MS } from '../../../../src/features/feed/impl/use-feed-controller';
import { RELEASE, RELEASE_REF, renderFeed } from './feed-harness';

const ANSWER = 'related-answer';
const ANSWER_MESSAGE = '2b4d6f8a-0c1e-5a3b-9d7f-4e6a8c0b2d1f';
const OTHER_REF = 'mobe://space-other-dev/feed/p.elsewhereaaaaaaaaaaaaaaaaa';
const HIDDEN_REF = 'mobe://space-mobe-dev/feed/p.hiddenaaaaaaaaaaaaaaaaaaaa';

afterEach(() => vi.useRealTimers());

describe('与我有关', () => {
  it('lists reply and mention events with their phrase kind and no cards', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'related' } } });
    await view.settled();
    expect(view.current().model.cards).toEqual([]);
    expect(view.current().model.related.map((item) => [item.eventId, item.kind, item.unread])).toEqual([
      [ANSWER, 'reply', true],
      ['related-mention', 'mention', false],
    ]);
    expect(view.current().model.header).toMatchObject({ title: '与我有关', subtitle: null, list: 'related' });
    expect(view.calls.some((call) => call.method === 'feed.list')).toBe(false);
  });

  it('opens the post with the reply aimed at the event’s message, and clears nothing by the click', async () => {
    const view = await renderFeed({ withReply: true }, { route: { filter: { kind: 'related' } } });
    await view.settled();
    act(() => view.current().actions.onOpenRelated?.(ANSWER));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', postId: RELEASE });
    view.rerender({ route: { postId: RELEASE } });
    await waitFor(() => expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.replies?.composer)
      .toMatchObject({ mode: 'open', replyTo: { messageId: ANSWER_MESSAGE } }));
    expect(view.calls.some((call) => call.method === 'feed.read')).toBe(false);
  });

  it('clears an unread event by its message after the dwell, and leaves a read one alone', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'related' } } });
    await view.settled();
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onRelatedVisible?.('related-mention', true));
    act(() => view.current().actions.onRelatedVisible?.(ANSWER, true));
    act(() => { vi.advanceTimersByTime(1200); });
    vi.useRealTimers();
    await waitFor(() => expect(view.current().model.related.find((item) => item.eventId === ANSWER)?.unread).toBe(false));
    expect(view.calls.filter((call) => call.method === 'feed.read').map((call) => call.params)).toEqual([{ messageIds: [ANSWER_MESSAGE] }]);
  });
});

describe('focus', () => {
  it('targets the routed post once, for 1.5 s', async () => {
    const view = await renderFeed({}, { route: { postId: RELEASE } });
    await waitFor(() => expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.targeted).toBe(true));
    expect(view.current().model.focusPostId).toBe(RELEASE);
    await waitFor(() => expect(view.current().model.cards.find((card) => card.postId === RELEASE)?.targeted).toBe(false), { timeout: FEED_TARGET_MS + 1000 });
  });

  it('says a hidden post is unavailable', async () => {
    const view = await renderFeed(
      { selection: { scenario: 'success', cases: { 'feed.get': 'hidden-post' } } },
      { route: { postId: 'p.hiddenaaaaaaaaaaaaaaaaaaaa' } },
    );
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.postUnavailable));
  });

  it('says loading failed, not that the post is gone, when the read fails for another reason', async () => {
    const view = await renderFeed({}, { route: { postId: 'p.hiddenaaaaaaaaaaaaaaaaaaaa' } });
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.loadFailed));
    expect(view.effects.toast).not.toHaveBeenCalledWith(FEED_COPY.postUnavailable);
  });
});

describe('landing a shared reference', () => {
  const resolves = (calls: readonly { method: string; params: unknown }[]) => calls.filter((call) => call.method === 'feed.ref.resolve');

  it('resolves with ref alone and replaces the route by the post', async () => {
    const view = await renderFeed({}, { route: { shareLink: RELEASE_REF } });
    await waitFor(() => expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', postId: RELEASE }));
    expect(resolves(view.calls).map((call) => call.params)).toEqual([{ ref: RELEASE_REF }]);
  });

  it('opens the post when it belongs to the viewed organisation', async () => {
    const view = await renderFeed({}, { route: { shareLink: RELEASE_REF }, viewedOrg: 'group-mobe-dev' });
    await waitFor(() => expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', postId: RELEASE }));
    expect(view.effects.toast).not.toHaveBeenCalled();
  });

  it('stays on the full list and says so when the post belongs to another organisation', async () => {
    const view = await renderFeed({}, { route: { shareLink: OTHER_REF }, viewedOrg: 'group-mobe-dev' });
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.orgMismatch));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed' });
  });

  it('does not compare organisations while none is viewed', async () => {
    const view = await renderFeed({}, { route: { shareLink: OTHER_REF }, viewedOrg: null });
    await waitFor(() => expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', postId: 'p.elsewhereaaaaaaaaaaaaaaaaa' }));
    expect(view.effects.toast).not.toHaveBeenCalled();
  });

  it('refuses a reference of another shape without asking the daemon', async () => {
    const view = await renderFeed({}, { route: { shareLink: 'https://example.com/post/1' } });
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.refInvalid));
    expect(resolves(view.calls)).toEqual([]);
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed' });
  });

  it('says a hidden post is unavailable', async () => {
    const view = await renderFeed({ selection: { scenario: 'error' } }, { route: { shareLink: HIDDEN_REF } });
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.postUnavailable));
  });
});

/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - Tests 「与我有关」, live-block focus and `mobe://feed/<conversationId>/<blockId>` reference landing over
 *   the Contract Mock examples.
 */
import { act, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../../src/features/feed';
import type { FeedBlocksApi } from '../../../../../src/features/feed/impl/blocks/feed-blocks-api';
import { FEED_TARGET_MS } from '../../../../../src/features/feed/impl/blocks/use-feed-blocks-controller';
import { GROUP_ID, RELEASE_BLOCK, RELEASE_KEY, RELEASE_REF, holdBack, renderFeed } from './feed-blocks-harness';

afterEach(() => vi.useRealTimers());

describe('与我有关', () => {
  it('lists reply and mention events and opens the live block aimed at the event message', async () => {
    const view = await renderFeed({ withReply: true }, { route: { filter: { kind: 'related' } } });
    await view.settled();
    expect(view.current().model.cards).toEqual([]);
    const unreadEvent = view.current().model.related.find((item) => item.unread);
    expect(unreadEvent).toBeTruthy();
    expect(view.current().model.header).toMatchObject({ title: '与我有关', subtitle: null, list: 'related' });
    expect(view.calls.some((call) => call.method === 'feed.blocks.list')).toBe(false);

    act(() => view.current().actions.onOpenRelated?.(unreadEvent!.eventId));
    expect(view.effects.navigate).toHaveBeenCalledWith({
      page: 'feed',
      block: { conversationId: unreadEvent!.conversationId, blockId: unreadEvent!.blockId },
    });
    expect(view.calls.some((call) => call.method === 'feed.blocks.read')).toBe(false);
  });

  it('clears an unread related event via unified feed.blocks.read({ items: [{ conversationId, blockId: messageId }] })', async () => {
    const view = await renderFeed({}, { route: { filter: { kind: 'related' } } });
    await view.settled();
    const unreadEvent = view.current().model.related.find((item) => item.unread)!;
    act(() => { window.dispatchEvent(new Event('focus')); });
    vi.useFakeTimers();
    act(() => view.current().actions.onRelatedVisible?.(unreadEvent.eventId, true));
    act(() => { vi.advanceTimersByTime(1200); });
    vi.useRealTimers();
    await waitFor(() => expect(view.calls.some((call) => call.method === 'feed.blocks.read')).toBe(true));
    expect(view.calls.find((call) => call.method === 'feed.blocks.read')?.params).toEqual({
      items: [{ conversationId: unreadEvent.conversationId, blockId: unreadEvent.messageId }],
    });
  });
});

describe('focus', () => {
  it('targets the routed live block once for 1.5 s', async () => {
    const view = await renderFeed({}, { route: { block: RELEASE_BLOCK } });
    await waitFor(() => expect(view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.targeted).toBe(true));
    expect(view.current().model.focusBlockKey).toBe(RELEASE_KEY);
    await waitFor(
      () => expect(view.current().model.cards.find((card) => card.blockKey === RELEASE_KEY)?.targeted).toBe(false),
      { timeout: FEED_TARGET_MS + 1000 },
    );
  });

  it('says a missing or forbidden live block is gone', async () => {
    const view = await renderFeed(
      { wrap: (api): FeedBlocksApi => ({ ...api, get: async () => ({ status: 'error', code: 'BLOCK_NOT_FOUND' }) }) },
      { route: { block: { conversationId: GROUP_ID, blockId: 'missing-block' } } },
    );
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.postUnavailable));
  });

  it('shows ORG_SPACE_NOT_JOINED sentence when focus read answers ORG_SPACE_NOT_JOINED', async () => {
    const view = await renderFeed(
      { wrap: (api): FeedBlocksApi => ({ ...api, get: async () => ({ status: 'error', code: 'ORG_SPACE_NOT_JOINED' }) }) },
      { route: { block: { conversationId: GROUP_ID, blockId: 'missing-block' } } },
    );
    await waitFor(() => expect(view.current().model).toMatchObject({ status: 'unavailable', errorText: FEED_COPY.notJoined, cards: [] }));
    expect(view.effects.toast).not.toHaveBeenCalled();
  });

  it('drops a focus read answered after the user left the block', async () => {
    const held = holdBack();
    const view = await renderFeed(
      {
        wrap: (api): FeedBlocksApi => ({
          ...api,
          list: async () => ({ status: 'ok', value: { items: [], total: 0, nextCursor: null } }),
          get: async (block, org) => { await held.gate; return api.get(block, org); },
        }),
      },
      { route: { block: RELEASE_BLOCK } },
    );
    await view.settled();
    view.rerender({ route: { filter: { kind: 'tag', tag: 'design' } } });
    await view.settled();
    await held.open();
    expect(view.current().model).toMatchObject({ status: 'empty', cards: [] });
  });
});

describe('landing a shared live-block reference', () => {
  const resolves = (calls: readonly { method: string; params: unknown }[]) => calls.filter((call) => call.method === 'feed.blocks.ref.resolve');

  it('resolves mobe://feed/<conversationId>/<blockId> with ref alone and navigates to the live block', async () => {
    const view = await renderFeed({}, { route: { shareLink: RELEASE_REF } });
    await waitFor(() => expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', block: RELEASE_BLOCK }));
    expect(resolves(view.calls).map((call) => call.params)).toEqual([{ ref: RELEASE_REF }]);
  });

  it('stays on the full list with orgMismatch when the block belongs to another viewed org', async () => {
    const view = await renderFeed({}, { route: { shareLink: RELEASE_REF }, viewedOrg: 'group-other' });
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.orgMismatch));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed' });
  });

  it('refuses legacy postId or non-mobe references without asking the daemon', async () => {
    const view = await renderFeed({}, { route: { shareLink: 'mobe://space-mobe-dev/feed/p.releasesharedaaaaaaaaaaaaa' } });
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(FEED_COPY.refInvalid));
    expect(resolves(view.calls)).toEqual([]);
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed' });
  });

  it('leaves the route alone when the reference resolves after leaving', async () => {
    const held = holdBack();
    let asked = false;
    const view = await renderFeed(
      { wrap: (api): FeedBlocksApi => ({ ...api, resolveRef: async (ref) => { asked = true; await held.gate; return api.resolveRef(ref); } }) },
      { route: { shareLink: RELEASE_REF } },
    );
    await waitFor(() => expect(asked).toBe(true));
    view.rerender({ route: {} });
    await held.open();
    expect(view.effects.navigate).not.toHaveBeenCalled();
    expect(view.effects.toast).not.toHaveBeenCalled();
  });
});

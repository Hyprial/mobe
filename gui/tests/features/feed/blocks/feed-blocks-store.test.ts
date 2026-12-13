/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.10, §2 store): the sidebar entry's shared `feed.blocks.status`
 * read. The port's `status` answers the contract's `news` and `quiet` examples in the order a test needs; each
 * answer waits on a gate the test opens, so a test can ask again or resubscribe while a read is out.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { contractExamples } from '../../../../src/dev/contract-mock';
import type { FeedBlocksApi } from '../../../../src/features/feed/impl/blocks/feed-blocks-api';
import { refreshFeedStatus, useFeedEntryBadge } from '../../../../src/features/feed/impl/blocks/feed-blocks-store';

type StatusValue = { hasUnreadPosts: boolean; relatedUnread: number };
const example = (name: string) => contractExamples('feed.blocks.status').find((item) => item.name === name)?.result as StatusValue;
const NEWS = example('news');
const QUIET = example('quiet');

function heldStatusPort(answers: readonly StatusValue[]) {
  const gates: Array<() => void> = [];
  let asked = 0;
  const status: FeedBlocksApi['status'] = async () => {
    const value = answers[Math.min(asked, answers.length - 1)];
    asked += 1;
    await new Promise<void>((resolve) => { gates.push(resolve); });
    return { status: 'ok', value };
  };
  const port = { status } as unknown as FeedBlocksApi;
  const openNext = () => act(async () => {
    gates.shift()?.();
    await new Promise((resolve) => setTimeout(resolve, 10));
  });
  return { port, openNext, asked: () => asked };
}

describe('the feed entry’s status', () => {
  it('reads again when a refresh is asked for while a read is out', async () => {
    const held = heldStatusPort([NEWS, QUIET]);
    const badge = renderHook(() => useFeedEntryBadge(held.port, null));
    expect(held.asked()).toBe(1);
    void refreshFeedStatus(held.port, null);
    await held.openNext();
    expect(badge.result.current).toBe(NEWS.relatedUnread);
    await waitFor(() => expect(held.asked()).toBe(2));
    await held.openNext();
    expect(badge.result.current).toBe(false);
    badge.unmount();
  });

  it('shows the answer for a subscriber that arrives while an older read is out', async () => {
    const held = heldStatusPort([QUIET, NEWS]);
    const first = renderHook(() => useFeedEntryBadge(held.port, 'group-mobe-dev'));
    first.unmount();
    const second = renderHook(() => useFeedEntryBadge(held.port, 'group-mobe-dev'));
    await held.openNext();
    await waitFor(() => expect(held.asked()).toBe(2));
    await held.openNext();
    expect(second.result.current).toBe(NEWS.relatedUnread);
    second.unmount();
  });
});

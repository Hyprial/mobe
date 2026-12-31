import assert from 'node:assert/strict';
import { test, vi } from 'vitest';

const { calls, unread, feed } = vi.hoisted(() => ({ calls: [], unread: vi.fn(), feed: vi.fn() }));
vi.mock('./member-unread.mjs', () => ({ memberUnread: unread }));
vi.mock('./member-feed.mjs', () => ({ memberFeed: feed }));
vi.mock('./journey.mjs', () => ({
  product: async (id, run) => {
    const steps = { check: vi.fn(), block: vi.fn() };
    await run(steps);
    calls.push([id, steps.check, steps.block]);
  },
  from: 'user:owner',
}));
vi.mock('./agent-unread.mjs', () => ({ agentUnread: () => calls.push(['agent']) }));
vi.mock('./post-room.mjs', () => ({ room: () => calls.push(['author']) }));
vi.mock('./notices.mjs', () => ({
  noticeDesk: () => calls.push(['group']),
  joinedAccounts: async ({ check, block }, exercise) => {
    calls.push(['members', check, block, exercise]);
  },
}));

test('F27.02 keeps both group checks and the Agent control and requires two members', async () => {
  calls.length = 0;
  await import('./notice-chats.mjs');
  const [id, check, block] = calls.at(-1);
  assert.equal(id, 'F27.02');
  assert.deepEqual(calls.slice(0, -1), [['group'], ['group'], ['agent'], ['members', check, block, unread]]);
});

test('F25.01 requires independent reader evidence alongside the author', async () => {
  calls.length = 0;
  await import('./feed-layout.mjs');
  const [id, check, block] = calls.at(-1);
  assert.equal(id, 'F25.01');
  assert.deepEqual(calls.slice(0, -1), [['author'], ['members', check, block, feed]]);
});

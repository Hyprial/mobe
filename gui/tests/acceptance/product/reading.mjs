/** Real unread recaps in one or two conversations. Check visibility against the scrollport, not just the viewport. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { desktop, postCard } from './journey.mjs';
import { feedDot, seedUnread, showFeed, unreadFeed } from './unread-state.mjs';

export async function reading(sameGroup, exercise, observe) {
  return desktop({
    seed: ipc => seedUnread(ipc, { sameGroup }),
    options: { env: { MOBE_USER_ID: undefined, MOBE_SENDER_AUTH_MODE: 'observe' } },
  }, async session => {
    const { page, ipc, fixture: [older, newer] } = session;
    assert.equal(older.conversationId === newer.conversationId, sameGroup);
    assert.notEqual(older.blockId, newer.blockId);
    assert.equal((await unreadFeed(ipc)).length, 2);
    await feedDot(page).waitFor();
    const verifyRead = await observe?.(page, newer);
    await showFeed(page);
    const first = postCard(page, newer);
    const last = postCard(page, older);
    await first.waitFor();
    const full = element => element.evaluate(node => {
      const r = node.getBoundingClientRect();
      if (r.top < 0 || r.bottom > innerHeight) return false;
      for (let el = node.parentElement; el; el = el.parentElement) {
        if (getComputedStyle(el).overflowY === 'visible') continue;
        const box = el.getBoundingClientRect();
        if (r.top < box.top || r.bottom > box.bottom) return false;
      }
      return true;
    });
    const geometry = [await full(first), await full(last)];
    console.log('initial complete cards', geometry, 'same conversation', sameGroup);
    assert.deepEqual(geometry, [true, false]);
    await exercise({ ...session, first, last, older, newer, verifyRead });
  });
}

export async function one({ ipc, page, count, older }, verifyTiming) {
  await delay(1800);
  const unread = await unreadFeed(ipc);
  console.log('after dwell', { unread: unread.length, writes: count('feed.blocks.read') });
  await verifyTiming?.();
  assert.deepEqual(unread, [older.blockId]);
  assert.equal(await feedDot(page).count(), 1);
  assert.equal(count('feed.blocks.read'), 1);
}

export async function both({ page, last, ipc }) {
  await page.setViewportSize({ width: 1440, height: 960 });
  await last.scrollIntoViewIfNeeded();
  await delay(1800);
  assert.deepEqual(await unreadFeed(ipc), []);
  assert.equal(await feedDot(page).count(), 0);
}

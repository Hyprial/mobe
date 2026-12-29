/** F27.03. Observe both sources across reading the first post, one notification and the remaining post. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { product } from './journey.mjs';
import { badge, noticeDesk, settle, show, visitMember } from './notices.mjs';
import { feedCards, feedDot, seedUnread, showFeed, unreadFeed } from './unread-state.mjs';

await product('F27.03', async ({ check }) => {
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { events: [a, b], data } } = session;
    await check('action', async () => {
      assert.equal((await unreadFeed(ipc)).length, 2);
      await feedDot(page).waitFor();
      await showFeed(page);
      await delay(1900);
      assert.deepEqual(await unreadFeed(ipc), [data[0].blockId]);
      assert.equal(await feedDot(page).count(), 1);
      await badge(page, 2);
      assert.deepEqual(await settle(session), [[b.id, true], [a.id, true]]);
    });
    await check('outcome', async () => {
      await show(page, b);
      await visitMember(page, b);
      const rows = await settle(session);
      assert.deepEqual(await unreadFeed(ipc), [data[0].blockId]);
      assert.equal(await feedDot(page).count(), 1);
      assert.deepEqual(rows, [[b.id, false], [a.id, true]]);
      await badge(page, 1);
    });
    await check('recovery', async () => {
      await showFeed(page);
      await page.setViewportSize({ width: 1440, height: 960 });
      await feedCards(page).last().scrollIntoViewIfNeeded();
      await delay(1900);
      assert.deepEqual(await unreadFeed(ipc), []);
      assert.equal(await feedDot(page).count(), 0);
      const state = await settle(session);
      await show(page, a);
      await visitMember(page, a);
      assert.deepEqual(await unreadFeed(ipc), []);
      assert.deepEqual(await settle(session), [[b.id, false], [a.id, false]]);
      assert.deepEqual(state, [[b.id, false], [a.id, true]]);
    });
  }, seedUnread);
});

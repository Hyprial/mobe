/** F27.09. Explicit action and cursor-control evidence are independent. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { badge, noticeDesk, popup, settle, show, snapshot } from './notices.mjs';
import { seedUnread, unreadChats, unreadFeed } from './unread-state.mjs';

async function allAction(page) {
  const target = button(page, /^(全部已读|全部标为已读|全部标记为已读)$/);
  if (!await target.count() && await button(popup(page), '全部').count()) {
    await button(popup(page), '全部').click();
    await popup(page).waitFor({ state: 'hidden' });
  }
  return target;
}

await product('F27.09', async ({ check, block }) => {
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { events: [a, b] } } = session;
    const before = await snapshot(ipc);
    const chats = await unreadChats(session);
    const feed = await unreadFeed(ipc);
    assert.deepEqual(chats, [1, 1]);
    assert.equal(feed.length, 2);
    await show(page, b);
    const target = await allAction(page);
    const preview = await settle(session);
    const available = await target.count() === 1;
    console.log('explicit all-read action present', available);
    await check('action', async () => {
      assert.ok(available);
      assert.deepEqual(preview, before);
      assert.equal(session.count('notifications.seen'), 0);
    });
    if (!available) return block('outcome', 'Explicit all-read action unavailable');
    await check('outcome', async () => {
      await target.click();
      await badge(page, 0);
      assert.deepEqual(await settle(session), [[b.id, false], [a.id, false]]);
      if (await target.isVisible() && await target.isEnabled()) await target.click();
      assert.deepEqual(await settle(session), [[b.id, false], [a.id, false]]);
      assert.deepEqual(await unreadChats(session), chats);
      assert.deepEqual(await unreadFeed(ipc), feed);
    });
  }, seedUnread);
  await noticeDesk(3, async ({ ipc, fixture: { events: [a, b, c] } }) => {
    await check('outcome', async () => {
      for (let i = 0; i < 2; i++) {
        const result = await ipc('notifications.seen', { throughSeq: b.seq });
        assert.equal(result.unseenCount, 1);
        assert.deepEqual(await snapshot(ipc), [[c.id, true], [b.id, false], [a.id, false]]);
      }
      console.log('old boundary replay preserves C twice');
    });
  });
  await noticeDesk(2, async session => {
    const { page, ipc, fixture: { events } } = session;
    const before = await snapshot(ipc);
    await show(page, events[1]);
    const target = await allAction(page);
    await page.context().setOffline(true);
    try {
      if (await target.isVisible() && await target.isEnabled()) await target.click();
      else return block('recovery', 'No explicit action to try while disconnected');
      await check('recovery', async () => {
        await delay(700);
        assert.deepEqual(await snapshot(ipc), before);
        assert.equal(await page.getByText(/已全部标为已读|操作成功/).count(), 0);
        await badge(page, 2);
      });
    } finally {
      await page.context().setOffline(false);
    }
  });
});

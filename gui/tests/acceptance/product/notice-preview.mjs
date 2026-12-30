/** F27.07. Observe both the persistent reader and the visual markers. */
import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { observeScroll, unreadPreview } from './preview-evidence.mjs';
import { badge, dismiss, noticeDesk, popup, row, settle, show, snapshot } from './notices.mjs';

await product('F27.07', async ({ check }) => {
  await noticeDesk(12, async session => {
    const { page, ipc, fixture: { events } } = session;
    await page.setViewportSize({ width: 1280, height: 430 });
    const before = await snapshot(ipc);
    await show(page, events.at(-1));
    const ids = events.map(item => item.id);
    const unchanged = async () => {
      assert.deepEqual(await settle(session), before);
      assert.equal(session.count('notifications.seen'), 0);
      assert.ok(await popup(page).evaluate(unreadPreview, ids));
      await badge(page, events.length);
    };
    await check('action', unchanged);
    await check('action', async () => {
      const first = row(page, events.at(-1));
      await first.hover();
      const probe = await first.evaluateHandle(observeScroll);
      try {
        await page.mouse.wheel(0, 490);
        await waitFor(() => probe.evaluate(state => state.moved()), 'notification preview scroll', 2500);
      } finally {
        try { await probe.evaluate(state => state.stop()); }
        finally { await probe.dispose(); }
      }
    });
    await check('action', unchanged);
    await check('outcome', async () => {
      await page.setViewportSize({ width: 1366, height: 800 });
      await dismiss(page);
      await show(page, events.at(-1));
      await unchanged();
    });
  });
  await noticeDesk(0, async ({ page, ipc, count }) => {
    await check('recovery', async () => {
      await show(page);
      assert.equal(await button(popup(page), /全部已读|管理|标为已读/).count(), 0);
      assert.deepEqual(await snapshot(ipc), []);
      assert.equal(count('notifications.seen'), 0);
    });
  });
});

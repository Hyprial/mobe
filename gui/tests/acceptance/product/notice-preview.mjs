/** F27.07. Observe both the persistent reader and the visual markers. */
import assert from 'node:assert/strict';
import { button, product } from './journey.mjs';
import { badge, dismiss, noticeDesk, popup, row, settle, show, snapshot } from './notices.mjs';

await product('F27.07', async ({ check }) => {
  await noticeDesk(12, async session => {
    const { page, ipc, fixture: { events } } = session;
    await page.setViewportSize({ width: 1280, height: 430 });
    const before = await snapshot(ipc);
    await show(page, events.at(-1));
    const first = await settle(session);
    await row(page, events.at(-1)).hover();
    await page.mouse.wheel(0, 490);
    await row(page, events[0]).scrollIntoViewIfNeeded();
    const scrolled = await popup(page).evaluate(root => [root, ...root.querySelectorAll('*')].some(el => el.scrollTop > 0));
    await page.setViewportSize({ width: 1366, height: 800 });
    await dismiss(page);
    await show(page, events.at(-1));
    await check('action', async () => {
      assert.deepEqual(first, before);
      assert.equal(session.count('notifications.seen'), 0);
      assert.ok(scrolled);
    });
    await check('outcome', async () => {
      assert.deepEqual(await settle(session), before);
      assert.equal(await popup(page).locator('.notifications-row__dot--unseen').count(), events.length);
      await badge(page, events.length);
    });
  });
  await noticeDesk(0, async ({ page, ipc }) => {
    await check('recovery', async () => {
      await show(page);
      assert.equal(await button(popup(page), /全部已读|管理|标为已读/).count(), 0);
      assert.deepEqual(await snapshot(ipc), []);
    });
  });
});

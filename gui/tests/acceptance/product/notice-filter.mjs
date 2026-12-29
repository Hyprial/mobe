/** F27.11. The first page holds 20. Select newer items before the oldest, never seed a read cursor as a substitute. */
import assert from 'node:assert/strict';
import { button, product } from './journey.mjs';
import { badge, noticeDesk, popup, row, settle, show, snapshot, visitMember } from './notices.mjs';

const filter = (page, text) => page.getByText(text, { exact: true }).first();
async function full(page, event) {
  await show(page, event);
  await button(popup(page), '全部').click();
  await popup(page).waitFor({ state: 'hidden' });
  await row(page, event).waitFor();
}

await product('F27.11', async ({ check, block }) => {
  await noticeDesk(21, async session => {
    const { page, ipc, fixture: { events } } = session;
    const oldest = events[0];
    const newest = events.at(-1);
    const before = await snapshot(ipc);
    await full(page, newest);
    const first = await settle(session);
    const available = await filter(page, '未读').isVisible();
    await check('action', async () => {
      assert.equal(await page.locator('[data-notification-id]').count(), 20);
      assert.equal(await row(page, oldest).count(), 0);
      await button(page, '加载更多').click();
      await row(page, oldest).waitFor();
      assert.equal(await page.locator('[data-notification-id]').count(), 21);
      assert.ok(available);
      await filter(page, '未读').click();
      await filter(page, '全部').click();
      assert.deepEqual(first, before);
      assert.deepEqual(await settle(session), before);
    });
    if (!available) return block('outcome', 'Unread filter unavailable');
    await check('outcome', async () => {
      for (const event of events.slice(1).reverse()) {
        await row(page, event).getByRole('button').click();
        await page.locator('[data-org-section="members"]').waitFor();
        await full(page, newest);
      }
      await badge(page, 1);
      const remaining = await snapshot(ipc);
      assert.deepEqual(remaining.filter(([, unread]) => unread), [[oldest.id, true]]);
      await filter(page, '未读').click();
      await row(page, oldest).waitFor();
      assert.equal(await page.locator('[data-notification-id]').count(), 1);
      assert.deepEqual(await snapshot(ipc), remaining);
      await visitMember(page, oldest);
      await badge(page, 0);
      await full(page, newest);
      await filter(page, '未读').click();
      await page.getByText(/没有未读|暂无未读/).first().waitFor();
      await filter(page, '全部').click();
      await row(page, newest).waitFor();
    });
  });
  await noticeDesk(0, async ({ page, ipc }) => {
    await check('recovery', async () => {
      await show(page);
      await button(popup(page), '全部').click();
      await filter(page, '未读').click({ timeout: 2500 });
      await page.getByText(/暂无通知|没有未读|暂无未读/).first().waitFor();
      await filter(page, '全部').click();
      assert.deepEqual(await snapshot(ipc), []);
    });
  });
});

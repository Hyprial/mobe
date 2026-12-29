/** F27.11. Open the newest entry first and verify the unread IDs on both pages before reading the rest. */
import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { badge, noticeDesk, popup, row, settle, show, snapshot, visitMember } from './notices.mjs';

const area = page => page.locator('[data-page="notifications"]');
const filter = (page, text) => area(page).getByText(text, { exact: true }).first();
const none = page => area(page).getByText(/^(?:没有|暂无|无)未读(?:通知)?$/);

async function pageIds(page, events) {
  const rows = area(page).locator('[data-notification-id]');
  await waitFor(async () => await rows.count() === events.length, 'notification page size', 5000);
  const ids = await rows.evaluateAll(items => items.map(item => item.getAttribute('data-notification-id')));
  assert.deepEqual(ids, events.map(event => event.id));
}

async function readFilter(page, count) {
  const selector = area(page).getByRole('button', { name: /^未读/ });
  const number = selector.getByText(String(count), { exact: true });
  await number.waitFor();
  await number.click();
  await waitFor(async () => await selector.getAttribute('aria-pressed') === 'true', 'unread selected', 4000);
}

async function full(page, event) {
  await show(page, event);
  await button(popup(page), '全部').click();
  await popup(page).waitFor({ state: 'hidden' });
  await row(page, event).waitFor();
}

await product('F27.11', async ({ check, block }) => {
  await noticeDesk(22, async session => {
    const { page, ipc, fixture: { events } } = session;
    const oldest = events[0];
    const newest = events.at(-1);
    const descending = [...events].reverse();
    const before = await snapshot(ipc);
    await full(page, newest);
    const first = await settle(session);
    const available = await filter(page, '未读').isVisible();
    await check('action', async () => {
      await pageIds(page, descending.slice(0, 20));
      assert.equal(await row(page, oldest).count(), 0);
      await button(page, '加载更多').click();
      await row(page, oldest).waitFor();
      await pageIds(page, descending);
      assert.ok(available);
      await readFilter(page, 22);
      await pageIds(page, descending.slice(0, 20));
      await filter(page, '全部').click();
      await row(page, newest).waitFor();
      assert.deepEqual(first, before);
      assert.deepEqual(await settle(session), before);
      assert.equal(session.count('notifications.seen'), 0);
    });
    if (!available) return block('outcome', 'Unread filter unavailable');
    await check('outcome', async () => {
      await visitMember(page, newest);
      await badge(page, 21);
      await full(page, newest);
      const unread = descending.slice(1);
      const split = [[newest.id, false], ...unread.map(event => [event.id, true])];
      assert.deepEqual(await snapshot(ipc), split);
      await readFilter(page, 21);
      await row(page, newest).waitFor({ state: 'detached' });
      await pageIds(page, unread.slice(0, 20));
      await button(page, '加载更多').click();
      await row(page, oldest).waitFor();
      await pageIds(page, unread);
      assert.deepEqual(await settle(session), split);
      assert.equal(session.count('notifications.seen'), 1);
      await filter(page, '全部').click();
      await row(page, newest).waitFor();
      for (const [index, event] of unread.slice(0, -1).entries()) {
        if (!await row(page, event).count()) await button(page, '加载更多').click();
        await visitMember(page, event);
        await badge(page, unread.length - index - 1);
        await full(page, newest);
      }
      await badge(page, 1);
      const remaining = await snapshot(ipc);
      assert.deepEqual(remaining.filter(([, unread]) => unread), [[oldest.id, true]]);
      await readFilter(page, 1);
      await row(page, oldest).waitFor();
      assert.equal(await page.locator('[data-notification-id]').count(), 1);
      assert.deepEqual(await snapshot(ipc), remaining);
      await visitMember(page, oldest);
      await badge(page, 0);
      await full(page, newest);
      await filter(page, '未读').click();
      await none(page).waitFor();
      await pageIds(page, []);
      await filter(page, '全部').click();
      await row(page, newest).waitFor();
      await button(page, '加载更多').click();
      await pageIds(page, descending);
      assert.deepEqual(await snapshot(ipc), descending.map(event => [event.id, false]));
      assert.equal(session.count('notifications.seen'), descending.length);
    });
  });
  await noticeDesk(0, async ({ page, ipc }) => {
    await check('recovery', async () => {
      await show(page);
      await button(popup(page), '全部').click();
      await filter(page, '暂无通知').waitFor();
      await filter(page, '未读').click({ timeout: 2500 });
      await none(page).waitFor();
      await filter(page, '全部').click();
      await filter(page, '暂无通知').waitFor();
      await pageIds(page, []);
      assert.deepEqual(await snapshot(ipc), []);
    });
  });
});

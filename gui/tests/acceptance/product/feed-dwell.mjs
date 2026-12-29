/** F25.09. Exercise the foreground interval with browser blur/focus events and a real shell popover. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { bar, button, product } from './journey.mjs';
import { one, reading } from './reading.mjs';
import { unreadFeed } from './unread-state.mjs';

await product('F25.09', async ({ check }) => {
  await reading(false, async session => {
    const { page, count, ipc } = session;
    const start = performance.now();
    const noReads = async () => {
      assert.equal(count('feed.blocks.read'), 0);
      assert.equal((await unreadFeed(ipc)).length, 2);
    };
    await page.evaluate(() => window.dispatchEvent(new Event('blur')));
    await delay(1450);
    await check('action', noReads);
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    const menu = button(bar(page), '新建');
    await menu.click();
    await page.getByRole('menu').first().waitFor();
    await delay(1550);
    await check('action', noReads);
    await page.keyboard.press('Escape');
    await page.getByRole('menu').first().waitFor({ state: 'hidden' });
    const visible = performance.now();
    await delay(640);
    await check('action', noReads);
    await check('outcome', async () => {
      assert.equal(await page.evaluate(() => document.hasFocus()), true);
      await one(session);
      assert.ok(performance.now() - visible >= 1200);
      assert.ok(visible > start);
    });
  });
  await reading(true, session => check('outcome', () => one(session)));
  await reading(false, async session => {
    const { page, ipc } = session;
    await page.context().setOffline(true);
    try {
      await delay(1800);
      await check('recovery', async () => {
        assert.equal((await unreadFeed(ipc)).length, 2);
        assert.equal(await session.first.locator('.feed-unread-dot').count(), 1);
      });
    } finally {
      await page.context().setOffline(false);
    }
  });
});

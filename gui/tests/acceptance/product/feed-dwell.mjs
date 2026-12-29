/** F25.09. Exercise the foreground interval with browser blur/focus events and a real shell popover. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { bar, button, product } from './journey.mjs';
import { one, reading } from './reading.mjs';
import { unreadFeed } from './unread-state.mjs';

await product('F25.09', async ({ check, block }) => {
  await reading(false, async session => {
    const { page, count, ipc } = session;
    const writes = [];
    page.on('request', request => {
      if (request.method() === 'POST' && request.url().endsWith('/feed.blocks.read')) writes.push(performance.now());
    });
    const noReads = async () => {
      assert.equal(count('feed.blocks.read'), 0);
      assert.equal((await unreadFeed(ipc)).length, 2);
    };
    const focus = await page.context().newCDPSession(page);
    await focus.send('Emulation.setFocusEmulationEnabled', { enabled: false });
    const opened = page.context().waitForEvent('page');
    await page.evaluate(() => { window.open('about:blank', '_blank', 'noopener'); });
    const background = await opened;
    try {
      await background.bringToFront();
      if (await page.evaluate(() => document.hasFocus())) {
        block('action', 'Browser did not move focus away from the feed');
      } else {
        await delay(1450);
        if (await page.evaluate(() => document.hasFocus())) block('action', 'Feed unexpectedly regained focus');
        await check('action', noReads);
      }
    } finally {
      await background.close();
      await page.bringToFront();
      await focus.detach();
    }
    const menu = button(bar(page), '新建');
    await menu.click();
    await page.getByRole('menu').first().waitFor();
    await delay(1550);
    await check('action', noReads);
    const close = performance.now();
    await page.keyboard.press('Escape');
    await page.getByRole('menu').first().waitFor({ state: 'hidden' });
    await delay(640);
    await check('action', noReads);
    await check('outcome', async () => {
      assert.equal(await page.evaluate(() => document.hasFocus()), true);
      await one(session);
      const elapsed = writes[0] - close;
      console.log('first read after overlay close in ms', Math.round(elapsed));
      assert.equal(writes.length, 1);
      assert.ok(elapsed >= 1200);
    });
  });
  await reading(true, session => check('outcome', () => one(session)));
  await reading(false, async session => {
    const { page, ipc, count, first, last } = session;
    const visiblePart = card => card.evaluate(node => new Promise(resolve => {
      const observer = new IntersectionObserver(([entry]) => {
        observer.disconnect();
        resolve(entry.intersectionRatio);
      });
      observer.observe(node);
    }));
    const partial = async () => {
      const [top, bottom] = await Promise.all([visiblePart(first), visiblePart(last)]);
      console.log('card visibility fractions', top, bottom);
      return top > 0 && top < 1 && bottom < 1;
    };
    const clip = async () => {
      await page.setViewportSize({ width: 1280, height: 254 });
      const clipped = await first.evaluate(card => {
        let container = card.parentElement;
        while (container && (!/auto|scroll/.test(getComputedStyle(container).overflowY)
          || container.scrollHeight <= container.clientHeight)) {
          container = container.parentElement;
        }
        if (!container) return null;
        const top = container.getBoundingClientRect().top;
        container.scrollTop += card.getBoundingClientRect().top - top + 12;
        const rect = card.getBoundingClientRect();
        return [rect.top, rect.bottom, top, container.scrollTop, container.clientHeight];
      });
      console.log('clipped rectangle', clipped);
      return clipped && clipped[0] < clipped[2] && clipped[1] > clipped[2];
    };
    let offlineAttempts;
    await page.context().setOffline(true);
    try {
      await delay(1800);
      await check('recovery', async () => {
        assert.equal((await unreadFeed(ipc)).length, 2);
        assert.equal(await first.locator('.feed-unread-dot').count(), 1);
        if (!await clip() || !await partial()) return block('recovery', 'Unable to clip the card while offline');
        offlineAttempts = count('feed.blocks.read');
        console.log('offline read attempts before reconnect', offlineAttempts);
      });
    } finally {
      await page.context().setOffline(false);
    }
    if (offlineAttempts === undefined) return;
    await check('recovery', async () => {
      await delay(1550);
      assert.equal(await page.evaluate(() => navigator.onLine), true);
      if (!await partial()) return block('recovery', 'Card no longer clipped after reconnect');
      assert.equal((await unreadFeed(ipc)).length, 2);
      assert.equal(count('feed.blocks.read'), offlineAttempts);
      console.log('reconnected with partial visibility, both unread, no new read request');
    });
  });
});

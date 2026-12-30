/** F25.09. Exercise the foreground interval with browser blur/focus events and a real shell popover. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { bar, button, product } from './journey.mjs';
import { one, reading } from './reading.mjs';
import { readInterval } from './reader-evidence.mjs';
import { unreadFeed } from './unread-state.mjs';

async function watchRead(page, target) {
  const writes = [];
  const read = request => new URL(request.url()).pathname.endsWith('/feed.blocks.read');
  const observe = request => {
    if (request.method() === 'POST' && read(request)) writes.push(request.postDataJSON()?.items);
  };
  page.on('request', observe);
  const monitor = await page.evaluateHandle(key => {
    const trace = [];
    let escape;
    const leaving = event => {
      if (event.key === 'Escape') escape = performance.now();
    };
    window.addEventListener('keydown', leaving, true);
    const shown = node => node.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
      node.getClientRects().length > 0;
    const complete = node => {
      if (!node || !shown(node)) return false;
      const r = node.getBoundingClientRect();
      if (!r.width || !r.height || r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth) return false;
      for (let parent = node.parentElement; parent; parent = parent.parentElement) {
        const style = getComputedStyle(parent);
        if (style.overflowY === 'visible' && style.overflowX === 'visible') continue;
        const box = parent.getBoundingClientRect();
        const top = box.top + parent.clientTop;
        const left = box.left + parent.clientLeft;
        if (style.overflowY !== 'visible' && (r.top < top || r.bottom > top + parent.clientHeight)) return false;
        if (style.overflowX !== 'visible' && (r.left < left || r.right > left + parent.clientWidth)) return false;
      }
      return [[.5, .5], [.1, .1], [.9, .1], [.1, .9], [.9, .9]].every(([x, y]) =>
        node.contains(document.elementFromPoint(r.left + x * r.width, r.top + y * r.height)));
    };
    let last;
    function sample() {
      const node = document.querySelector('[data-page="feed"] [data-block-key="' + CSS.escape(key) + '"]');
      const state = {
        focused: document.hasFocus(), visible: document.visibilityState === 'visible', online: navigator.onLine,
        clear: ![...document.querySelectorAll('[role="menu"],[role="dialog"],[aria-modal="true"]')].some(shown),
        full: complete(node),
      };
      if (!last || Object.keys(state).some(k => state[k] !== last[k])) {
        trace.push({ at: performance.now(), ...state });
        last = state;
      }
    }
    const events = ['resize', 'scroll', 'focus', 'blur', 'visibilitychange', 'online', 'offline'];
    for (const type of events) window.addEventListener(type, sample, true);
    const observer = new MutationObserver(sample);
    observer.observe(document.body, { attributes: true, childList: true, subtree: true });
    let frame;
    function tick() {
      sample();
      frame = requestAnimationFrame(tick);
    }
    tick();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      for (const type of events) window.removeEventListener(type, sample, true);
      const starts = performance.getEntriesByType('resource')
        .filter(r => new URL(r.name).pathname.endsWith('/feed.blocks.read')).map(r => r.startTime);
      window.removeEventListener('keydown', leaving, true);
      return { trace, starts, escape };
    };
  }, target.conversationId + '/' + target.blockId);
  return async requireOverlay => {
    const { trace, starts, escape } = await monitor.evaluate(stop => stop());
    await monitor.dispose();
    page.off('request', observe);
    assert.equal(starts.length, 1);
    assert.equal(writes.length, 1);
    if (requireOverlay) {
      assert.ok(Number.isFinite(escape) && trace.some(row => !row.clear && row.full && row.at < escape));
      const cleared = trace.find(row => row.clear && row.at >= escape);
      assert.ok(cleared && cleared.at <= starts[0]);
      console.log('overlay visible after Escape in ms', Math.round(cleared.at - escape));
    }
    const elapsed = readInterval(trace, starts[0], writes[0], target);
    console.log('first target read after continuous visibility in ms', elapsed);
    assert.ok(elapsed !== null && elapsed >= 1200);
  };
}

await product('F25.09', async ({ check, block }) => {
  await reading(false, async session => {
    const { page, count, ipc } = session;
    const { verifyRead } = session;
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
    await page.keyboard.press('Escape');
    await page.getByRole('menu').first().waitFor({ state: 'hidden' });
    await delay(640);
    await check('action', noReads);
    await check('outcome', async () => {
      assert.equal(await page.evaluate(() => document.hasFocus()), true);
      await one(session, () => verifyRead(true));
    });
  }, watchRead);
  await reading(true, session => check('outcome', async () => {
    await one(session, () => session.verifyRead(false));
  }), watchRead);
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

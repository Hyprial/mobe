/**
 * Decision record (#1354, 2026-12-20)
 * - The unpaired mobile page is longer than a phone screen, so its lower form must be reachable by the user's own
 *   touch scrolling. Scrolling uses CDP `Input.synthesizeScrollGesture` with a touch source, never
 *   `scrollIntoView`/`locator.click`, because a programmatic scroll moves even an `overflow: hidden` box and would
 *   hide the defect.
 * - Each phone size is checked at full height and with 260 px taken by an on-screen keyboard. The submit control
 *   must end inside the safe area, be the topmost element at its centre, and a tap on it must reach the bridge.
 * - The bridge is a layout stub on `window.__MOBE_MOBILE_BRIDGE__`, as in `mobile-footer.acceptance.mjs`; no
 *   request is fulfilled by the test.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';
import { launchBrowser } from '../support/browser.mjs';

const insets = { top: 44, right: 0, bottom: 34, left: 0 };
const keyboard = 260;

function unpairedBridge() {
  const state = {
    status: 'unpaired',
    hosts: [{ targetHost: 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa', label: 'Target PC', port: 7448, active: false, paired: false }],
  };
  window.__pairCalls = [];
  window.__MOBE_MOBILE_BRIDGE__ = {
    shellState: async () => state,
    startPairing: async (...args) => { window.__pairCalls.push(args); return state; },
    invoke: async () => { throw new Error('Layout only'); },
  };
}

function inside(rect, width, height) {
  return rect && rect.y >= insets.top && rect.y + rect.height <= height - insets.bottom
    && rect.x >= insets.left && rect.x + rect.width <= width - insets.right;
}

async function swipeUntilVisible(page, session, locator) {
  const { width, height } = page.viewportSize();
  for (let attempt = 0; attempt < 12; attempt += 1) {
    if (inside(await locator.boundingBox(), width, height)) return attempt;
    await session.send('Input.synthesizeScrollGesture', {
      x: Math.round(width / 2), y: Math.round(height * 0.7), yDistance: -Math.round(height * 0.4),
      gestureSourceType: 'touch', speed: 3000,
    });
  }
  const rect = await locator.boundingBox();
  assert.fail(`not reachable by touch scrolling at ${width}×${height}: ${JSON.stringify(rect)}`);
}

async function tapCentre(page, locator) {
  const rect = await locator.boundingBox();
  const x = rect.x + rect.width / 2;
  const y = rect.y + rect.height / 2;
  assert.equal(await locator.evaluate((el, [px, py]) => el.contains(document.elementFromPoint(px, py)), [x, y]),
    true, 'control is covered at its centre');
  await page.touchscreen.tap(x, y);
}

test('unpaired mobile page scrolls its pairing form into reach at phone sizes', async t => {
  const server = await createServer({ mode: 'test', server: { port: 0 } });
  t.after(() => server.close());
  await server.listen();
  const browser = await launchBrowser();
  t.after(() => browser.close());
  for (const [width, height] of [[320, 568], [375, 667], [390, 844]]) {
    for (const available of [height, height - keyboard]) {
      await t.test(`${width}×${height}, ${available}px available`, async child => {
        const page = await browser.newPage({ viewport: { width, height }, hasTouch: true, isMobile: true });
        child.after(() => page.close());
        page.setDefaultTimeout(10000);
        const session = await page.context().newCDPSession(page);
        await session.send('Emulation.setSafeAreaInsetsOverride', { insets });
        await page.addInitScript(unpairedBridge);
        await page.goto(server.resolvedUrls.local[0]);
        await page.getByRole('heading', { name: '配对并连接目标电脑' }).waitFor();
        await page.evaluate(() => document.fonts.ready);
        await page.setViewportSize({ width, height: available });

        const code = page.getByRole('textbox', { name: '8 位配对短码或配对码 JSON' });
        await swipeUntilVisible(page, session, code);
        await tapCentre(page, code);
        await page.keyboard.type('48213057');

        const submit = page.getByRole('button', { name: '发起配对', exact: true });
        await swipeUntilVisible(page, session, submit);
        await tapCentre(page, submit);
        await page.waitForFunction(() => window.__pairCalls.length === 1);
        assert.deepEqual(await page.evaluate(() => window.__pairCalls[0]),
          ['h.aaaaaaaaaaaaaaaaaaaaaaaaaa', '48213057', 'My Phone']);
      });
    }
  }
});

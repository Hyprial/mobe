/**
 * Decision record (#1387, 2026-12-20)
 * - WebKit on iOS zooms the page when a text control under 16px gets focus and keeps the zoom after the field is
 *   no longer focused; a 13px pairing field left the connected shell at 1.23x on the iOS simulator. Chromium does
 *   not auto-zoom, so this test checks the cause instead: on a coarse pointer every text control computes to at
 *   least 16px. The iOS simulator probe is the real check.
 * - Controls are checked on the unpaired page (real pairing form) and on controls injected inside the mounted app
 *   with the page's own field classes, so any feature's input, textarea, select or contenteditable is covered.
 * - The bridge is a layout stub on `window.__MOBE_MOBILE_BRIDGE__`, as in `mobile-footer.acceptance.mjs`.
 */
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import { launchBrowser } from '../support/browser.mjs';

const guiRoot = fileURLToPath(new URL('../../../', import.meta.url));

function unpairedBridge() {
  const state = {
    status: 'unpaired',
    hosts: [{ targetHost: 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa', label: 'Target PC', port: 7448, active: false, paired: false }],
  };
  window.__MOBE_MOBILE_BRIDGE__ = {
    shellState: async () => state,
    invoke: async () => { throw new Error('Layout only'); },
  };
}

const textControls = [
  'input:not([type="checkbox"]):not([type="radio"]):not([type="range"]):not([type="button"])'
    + ':not([type="submit"]):not([type="reset"]):not([type="file"]):not([type="color"]):not([type="hidden"])',
  'textarea', 'select', '[contenteditable]:not([contenteditable="false"])',
].join(', ');

function injectControls() {
  const host = document.createElement('div');
  host.className = 'mobile-shell__field';
  host.innerHTML = '<input type="text"><input type="search"><textarea></textarea><select><option>a</option></select>'
    + '<div contenteditable="true">x</div>';
  document.querySelector('main').appendChild(host);
}

test('text controls are at least 16px on coarse pointers so iOS does not zoom on focus', async t => {
  const server = await createServer({
    root: guiRoot,
    configFile: resolve(guiRoot, 'vite.config.ts'),
    mode: 'test',
    server: { port: 0 },
  });
  t.after(() => server.close());
  await server.listen();
  const browser = await launchBrowser();
  t.after(() => browser.close());
  for (const [width, height] of [[320, 568], [375, 667]]) {
    await t.test(`${width}×${height}`, async () => {
      const page = await browser.newPage({ viewport: { width, height }, hasTouch: true, isMobile: true });
      t.after(() => page.close());
      page.setDefaultTimeout(10000);
      await page.addInitScript(unpairedBridge);
      await page.goto(server.resolvedUrls.local[0]);
      await page.getByRole('heading', { name: '配对并连接目标电脑' }).waitFor();
      assert.equal(await page.evaluate(() => matchMedia('(pointer: coarse)').matches), true);
      await page.evaluate(injectControls);
      const sizes = await page.evaluate(selector => [...document.querySelectorAll(selector)].map(el => ({
        tag: el.tagName.toLowerCase(), cls: el.className || el.parentElement.className,
        px: parseFloat(getComputedStyle(el).fontSize),
      })), textControls);
      assert.ok(sizes.length >= 9, `expected the pairing form and injected controls, got ${sizes.length}`);
      const small = sizes.filter(size => size.px < 16);
      assert.deepEqual(small, [], `text controls under 16px at ${width}×${height}`);
    });
  }
});

import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import { launchBrowser } from '../support/browser.mjs';

const root = fileURLToPath(new URL('../../../', import.meta.url));

function disconnectedBridge() {
  const targetHost = 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa';
  window.__MOBE_MOBILE_BRIDGE__ = {
    shellState: async () => ({
      status: 'disconnected', targetHost,
      hosts: [{ targetHost, label: 'Computer'.repeat(10), port: 7448, active: false, paired: true }],
      error: { code: 'IPC_TIMEOUT', dispatch: 'not-dispatched', message: 'Connection'.repeat(10) },
    }),
    invoke: async () => { throw new Error('layout only'); },
  };
}

test('phone offline notice stays centered, wraps and remains actionable after resize', async t => {
  const server = await createServer({
    root, configFile: resolve(root, 'vite.config.ts'), mode: 'test', server: { port: 0 },
  });
  t.after(() => server.close());
  await server.listen();
  const browser = await launchBrowser();
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  await page.addInitScript(disconnectedBridge);
  await page.goto(server.resolvedUrls.local[0]);
  const card = page.locator('[data-page="mobile-disconnected"]');
  await card.waitFor();
  for (const [width, height] of [[390, 844], [768, 1024], [320, 370]]) {
    await page.setViewportSize({ width, height });
    await page.evaluate(() => document.fonts.ready);
    const bounds = await card.boundingBox();
    assert.ok(Math.abs(bounds.x + bounds.width / 2 - width / 2) <= 1);
    if (bounds.height < height - 100) assert.ok(Math.abs(bounds.y + bounds.height / 2 - height / 2) <= 1);
    assert.equal(await card.evaluate(node => node.scrollWidth <= node.clientWidth + 1), true);
    await page.getByRole('button', { name: '重新连接' }).click({ trial: true });
  }
});

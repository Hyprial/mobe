/**
 * Mobile footer acceptance. The account sheet is measured after its own entry animation ends
 * (GUI refresh batch 2, 2026-12-20): it rises 8px and fades in, so its box and opacity settle then.
 */
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import { launchBrowser } from '../support/browser.mjs';

const guiRoot = fileURLToPath(new URL('../../../', import.meta.url));

const insets = { top: 44, right: 8, bottom: 34, left: 8 };

function connectedBridge() {
  const targetHost = 'h.aaaaaaaaaaaaaaaaaaaaaaaaaa';
  window.__MOBE_MOBILE_BRIDGE__ = {
    shellState: async () => ({
      status: 'connected',
      targetHost,
      hosts: [{ targetHost, label: 'Target PC', port: 7448, active: true, paired: true }],
      descriptor: {
        interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: '1:1',
        catalogDigest: 'sha256:' + 'b'.repeat(64), ownerScope: 'user:owner',
        methods: [{ name: 'daemon.status', callable: true, state: 'available', mutates: false }],
        verifiedWrites: [],
      },
    }),
    invoke: async () => { throw new Error('Layout only'); },
  };
}

async function tap(page, name) {
  const button = page.getByRole('button', { name, exact: true });
  await button.waitFor();
  const rect = await button.boundingBox();
  const { width, height } = page.viewportSize();
  assert.ok(rect && rect.y >= insets.top && rect.y + rect.height <= height - insets.bottom
    && rect.x >= insets.left && rect.x + rect.width <= width - insets.right,
  `${name} outside safe area at ${width}×${height}: ${JSON.stringify(rect)}`);
  await page.touchscreen.tap(rect.x + rect.width / 2, rect.y + rect.height / 2);
}

test('connected mobile shell keeps footer and Back reachable without scrolling', async t => {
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
  for (const [width, height] of [[375, 667], [390, 844], [820, 1024], [821, 1024]]) {
    await t.test(`${width}×${height}`, async child => {
      const page = await browser.newPage({
        viewport: { width, height }, hasTouch: true, colorScheme: width % 2 ? 'dark' : 'light',
      });
      child.after(() => page.close());
      page.setDefaultTimeout(10000);
      const session = await page.context().newCDPSession(page);
      await session.send('Emulation.setSafeAreaInsetsOverride', { insets });
      await page.addInitScript(connectedBridge);
      await page.goto(server.resolvedUrls.local[0]);
      const bar = page.getByRole('region', { name: '目标电脑切换栏' });
      await bar.waitFor();
      await page.evaluate(() => document.fonts.ready);
      for (const available of [height, height - 260]) {
        await page.setViewportSize({ width, height: available });
        await tap(page, '我的账号');
        const menu = page.locator('.app-anchored__layer').filter({ has: page.getByRole('menu', { name: '账号' }) });
        await menu.waitFor();
        await menu.evaluate(el => Promise.all(el.getAnimations().map(animation => animation.finished)));
        const bounds = await menu.boundingBox();
        assert.ok(bounds.y + bounds.height <= available - insets.bottom);
        assert.equal(await menu.evaluate(el => {
          const style = getComputedStyle(el);
          return style.opacity === '1' && style.backgroundColor !== 'rgba(0, 0, 0, 0)'
            && style.backgroundColor === getComputedStyle(document.querySelector('.mobile-shell__bar')).backgroundColor;
        }), true, 'account menu must cover the footer with the shell surface');
        await tap(page, '用户设置');
        await page.locator('[data-shell-page="settings"]').waitFor();
        await tap(page, width <= 820 ? '返回' : '返回对话');
        await page.locator('[data-shell-page="chat"]').waitFor();
        await tap(page, /^设备/);
        await page.locator('.device-popover').waitFor();
        await page.keyboard.press('Escape');
        await page.locator('.device-popover').waitFor({ state: 'hidden' });
        const header = await bar.boundingBox();
        const frame = await page.locator('.app-frame').boundingBox();
        assert.ok(header.y >= insets.top && frame.y >= header.y + header.height);
        assert.equal(frame.y + frame.height, available - insets.bottom);
      }
    });
  }
});

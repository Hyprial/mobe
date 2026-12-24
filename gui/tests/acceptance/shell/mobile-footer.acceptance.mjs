/**
 * Mobile footer acceptance. The account sheet is measured after its own entry animation ends
 * (GUI refresh batch 2, 2026-12-20): it rises 8px and fades in, so its box and opacity settle then.
 * The connected phone has no connection bar (#1487, 2026-12-20): the toolbar sits under the top inset, and the
 * device entry holds 「电脑」 with 添加电脑 and 断开连接 inside the safe area.
 * At 820px and below a shared button answers a press anywhere in the 44px square around its centre (#2615,
 *   2026-12-24), whatever size it is drawn at.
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
  if (width <= 820) {
    const missed = await button.evaluate(el => {
      const box = el.getBoundingClientRect();
      const x = box.left + box.width / 2;
      const y = box.top + box.height / 2;
      return [[-21, 0], [21, 0], [0, -21], [0, 21]].filter(([dx, dy]) => !el.contains(document.elementFromPoint(x + dx, y + dy)));
    });
    assert.deepEqual(missed, [], `${name} must answer a press across 44×44 at ${width}×${height}`);
  }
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
      await page.getByRole('navigation', { name: '侧栏' }).waitFor();
      assert.equal(await page.getByRole('region', { name: '目标电脑切换栏' }).count(), 0);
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
            && style.backgroundColor === (() => {
              const probe = document.body.appendChild(document.createElement('div'));
              probe.style.background = 'var(--ui-surface)';
              const surface = getComputedStyle(probe).backgroundColor;
              probe.remove();
              return surface;
            })();
        }), true, 'account menu must cover the footer with the shell surface');
        await tap(page, '用户设置');
        await page.locator('[data-shell-page="settings"]').waitFor();
        await tap(page, width <= 820 ? '返回' : '返回对话');
        await page.locator('[data-shell-page="chat"]').waitFor();
        await tap(page, /^设备/);
        const hosts = page.getByRole('region', { name: '电脑' });
        await hosts.waitFor();
        for (const name of ['添加电脑', '断开连接']) {
          const control = await hosts.getByRole('button', { name, exact: true }).boundingBox();
          assert.ok(control && control.y >= insets.top && control.y + control.height <= available - insets.bottom,
            `${name} outside safe area: ${JSON.stringify(control)}`);
        }
        await page.keyboard.press('Escape');
        await page.locator('.device-popover').waitFor({ state: 'hidden' });
        await tap(page, width % 2 ? '切换到浅色' : '切换到深色');
        await tap(page, width % 2 ? '切换到深色' : '切换到浅色');
        const frame = await page.locator('.app-frame').boundingBox();
        assert.ok(frame.y >= insets.top);
        assert.equal(frame.y + frame.height, available - insets.bottom);
      }
    });
  }
});

import assert from 'node:assert/strict';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { withOrgApp } from './acceptance/org/org-page.mjs';
import { browserExecutable } from './support/browser.mjs';
import { openParityPage, parityUrl, startParityServers } from './support/dev-parity-browser.mjs';
import { inspectPopover, inspectSidebar } from './support/popover-browser.mjs';

for (const mode of ['dev', 'normal']) {
  test('all sidebar popovers on the ' + mode + ' entry', { timeout: 240_000 }, async () => {
    await withOrgApp({ prefix: 'popover-', mode, scenario: 'success' }, async ({ app }) => {
      await inspectSidebar(app.page, mode);
      const { page } = app;
      await page.getByRole('navigation', { name: '侧栏' }).getByRole('button', { name: /^动态/ }).click();
      await page.getByRole('button', { name: '筛选', exact: true }).click();
      const menu = page.getByRole('menu', { name: '筛选' });
      await menu.waitFor();
      assert.ok(await menu.evaluate(el => {
        const wrapper = el.closest('.ui-menu');
        const row = el.querySelector('[role="menuitem"]');
        const style = getComputedStyle(wrapper);
        return !wrapper.closest('.app-popover')
          && style.boxShadow === 'none'
          && style.paddingLeft === style.getPropertyValue('--ui-menu-padding').trim()
          && getComputedStyle(row).borderTopLeftRadius === style.getPropertyValue('--ui-menu-standalone-radius').trim();
      }), 'standalone filter menu inherited sidebar styles');
      await page.keyboard.press('Escape');
      await menu.waitFor({ state: 'hidden' });
      assert.deepEqual(app.errors, []);
    });
  });
}

test('short notification panel and account surface in preview and dist-parity', async t => {
  const servers = await startParityServers();
  t.after(() => servers.dev.close());
  t.after(() => servers.production.close());
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const problems = [];
  for (const entry of ['dev', 'production']) {
    for (const width of [1440, 390]) {
      const { page, context } = await openParityPage(browser, {
        url: parityUrl(servers[entry].url, { scenario: 'j2=m04' }),
        viewport: { width, height: width === 390 ? 844 : 900 },
      });
      try {
        for (const name of ['account', 'bell']) {
          const label = ['parity', entry, width, name].join('-');
          problems.push(...await inspectPopover(page, name, label, { unavailable: true }));
        }
        await page.getByRole('button', { name: '我的账号' }).click();
        await page.getByRole('menuitem', { name: '退出本机登录' }).click();
        await page.getByRole('dialog').getByRole('button', { name: '退出登录' }).click();
        await page.getByRole('button', { name: '去登录' }).waitFor();
        const label = ['signed-out', entry, width].join('-');
        problems.push(...await inspectPopover(page, 'account', label, { signedOut: true }));
      } finally {
        await context.close();
      }
    }
  }
  assert.deepEqual(problems, []);
});

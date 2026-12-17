import assert from 'node:assert/strict';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { withOrgApp } from './acceptance/org/org-page.mjs';
import { withContractMockView } from './support/contract-mock-gui.mjs';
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
        await page.getByRole('button', { name: '立即加入' }).waitFor();
        const label = ['signed-out', entry, width].join('-');
        problems.push(...await inspectPopover(page, 'account', label, { signedOut: true }));
      } finally {
        await context.close();
      }
    }
  }
  assert.deepEqual(problems, []);
});

test('contacts and chat stay usable in the narrowest desktop column with a panel open', async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const cases = {
    targets: 'multi-org-directory',
    'org.list': 'multi-org-with-sub-org',
    'conversations.list': 'with-groups',
    'conversations.history': 'group-page',
  };
  await withContractMockView({ cases }, async view => {
    const page = await browser.newPage({ viewport: { width: 821, height: 900 }, reducedMotion: 'reduce' });
    const button = name => page.getByRole('button', { name, exact: true });
    page.setDefaultTimeout(15_000);
    const main = page.getByRole('main');
    const issues = [];
    async function inspect(name) {
      await page.locator('.app-frame--panel').waitFor();
      await page.evaluate(() => document.fonts.ready);
      const failures = await main.evaluate(root => [root, ...root.querySelectorAll(
        '.contacts__row, .ui-list-row, .chat-view__head, .chat-composer-float__row, .ui-shell-page__header',
      )].filter(el => el.scrollWidth > el.clientWidth + 1).map(el => [el.className, el.scrollWidth, el.clientWidth]));
      if (failures.length) issues.push({ name, failures });
      const labels = main.locator('.contacts__row .ui-list-row__title, .chat-view__subject-name, .chat-composer-float__input');
      const widths = await labels.evaluateAll(els => els.map(el => el.clientWidth));
      if (!widths.length || widths.some(width => width === 0)) issues.push({ name, widths });
      if (process.env.MOBE_LAYOUT_SHOTS) {
        const box = await main.boundingBox();
        const height = name === 'chat' ? 200 : 400;
        const y = name === 'chat' ? box.y + box.height - height : box.y;
        await page.screenshot({ path: process.env.MOBE_LAYOUT_SHOTS + '/' + name + '.png', clip: { ...box, y, height } });
      }
    }
    await page.goto(view.launchUrl());
    await page.locator('.recents .ui-list-row').first().waitFor();
    await button('我的账号').click();
    await page.getByRole('menuitem', { name: '通讯录' }).click();
    await main.locator('[data-contacts-group="local-users"] .ui-list-row').first().waitFor();
    await main.getByRole('button', { name: /^给 .* 发消息$/ }).first().waitFor();
    await main.locator('.contacts__row:not(:has(.ui-button)) .ui-list-row').filter({ hasText: 'worker' }).click();
    await button('关闭面板').waitFor();
    await inspect('contacts');
    await button('新增本地用户').click({ trial: true });
    await main.getByRole('button', { name: /^给 .* 发消息$/ }).first().click({ trial: true });
    await button('关闭面板').click();
    await button('返回对话').click();
    await page.locator('.recents .ui-list-row').first().click();
    await button('打开对象面板').click();
    await button('关闭面板').waitFor();
    await main.locator('.chat-message__bubble').first().waitFor();
    await inspect('chat');
    assert.deepEqual(issues, []);
    const input = main.getByRole('textbox', { name: '发消息' });
    await input.fill('测试');
    await button('发送').click({ trial: true });
    await button('关闭面板').click();
    await page.close();
  });
});

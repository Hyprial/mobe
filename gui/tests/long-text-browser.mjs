import assert from 'node:assert/strict';
import { join } from 'node:path';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { withDigest } from '../contract-mock/contract.ts';
import { loadTable } from '../contract-mock/serve.ts';
import { browserExecutable } from './support/browser.mjs';
import { withContractMockView } from './support/contract-mock-gui.mjs';

const cjk = '组织名称'.repeat(50);
const token = 'X'.repeat(300);
const mixed = '🧑🏽‍💻العربية🚀עברית'.repeat(18);

function longExamples() {
  const { digest, ...projection } = loadTable();
  const cases = {};
  function example(method, name) {
    cases[method] = name;
    return projection.methods[method].examples.find(entry => entry.name === name).result;
  }
  const orgs = example('org.list', 'multi-org-with-sub-org').orgs;
  [orgs[0].name, orgs[1].name, orgs[2].name] = [token, mixed, cjk];
  example('conversations.list', 'with-groups').conversations[0].title = cjk;
  const group = example('conversations.get', 'release-group');
  group.title = cjk;
  group.members[1].displayName = mixed;
  example('conversations.history', 'group-page').entries.at(-1).message = token + '.txt';
  example('org.invite', 'invite-created').link += token;
  example('onboarding.status', 'authenticated-device-pending').username = mixed;
  example('user.profile.get', 'named').displayName = mixed;
  example('user.device.list', 'three-devices').devices[0].name = token;
  example('identity.users.list', 'listed').users[0].displayName = cjk;
  example('targets', 'multi-org-directory').targets[0].displayName = mixed;
  example('user.provider.list', 'accepted').providers[0].provider = token;
  example('notifications.list', 'three-kinds').items[0].text += token;
  example('adapter.list', 'one-online-adapter').adapters[0].name = token;
  example('user.provider.models', 'accepted').models[1].name = token;
  example('agent.library.list', 'three-items').items[0].title = token + '.md';
  example('feed.blocks.list', 'all-items').items[0].author.displayName = mixed;
  return { cases, table: withDigest(projection) };
}

async function assertTruncated(locator, expected) {
  await locator.waitFor();
  assert.equal(await locator.textContent(), expected);
  assert.equal(await locator.getAttribute('title'), expected);
  assert.ok(await locator.evaluate(el => {
    const style = getComputedStyle(el);
    return el.clientWidth > 0 && el.scrollWidth > el.clientWidth &&
      style.overflowX === 'hidden' && style.whiteSpace === 'nowrap' && style.textOverflow === 'ellipsis';
  }), String(locator) + ' should show an ellipsis');
}

async function inspect(page, label) {
  const issues = await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const problems = [];
    const root = document.documentElement;
    if (root.scrollWidth > root.clientWidth) problems.push('horizontal page scroll');
    for (const el of document.querySelectorAll('body *')) {
      if (!(el instanceof HTMLElement) || !el.getClientRects().length) continue;
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      if (style.visibility !== 'visible' || style.clip !== 'auto' || !rect.width) continue;
      const name = el.classList[0] || el.localName;
      if (el.matches('span, strong') && el.parentElement.closest('.ui-truncate')) continue;
      const parent = el.parentElement;
      const bounds = parent.getBoundingClientRect();
      const outside = rect.left < -1 || rect.right > innerWidth + 1;
      if (outside || (['static', 'relative'].includes(style.position) && bounds.width &&
          (rect.left < bounds.left - 1 || rect.right > bounds.right + 1))) {
        problems.push(name + ' outside ' + (parent.classList[0] || parent.localName) + ' ' + Math.round(rect.width) + '/' + Math.round(bounds.width));
      }
      const overlay = style.overflowX === 'visible' && el.querySelector('.app-anchored__layer');
      if (el.clientWidth && el.scrollWidth > el.clientWidth + 1 && !overlay && !el.matches('input, textarea')) {
        if (style.textOverflow === 'ellipsis' && style.overflowX === 'hidden') {
          if (el.title !== el.textContent) problems.push(name + ' missing title');
        } else problems.push(name + ' scroll ' + el.scrollWidth + '/' + el.clientWidth);
      }
    }
    return [...new Set(problems)];
  });
  if (process.env.MOBE_LAYOUT_SHOTS) {
    await page.screenshot({ path: join(process.env.MOBE_LAYOUT_SHOTS, page.viewportSize().width + '-' + label + '.png') });
  }
  assert.deepEqual(issues, [], label + ' at ' + page.viewportSize().width + 'px: ' + issues.join(', '));
}

test('long text stays inside the shell and page actions remain reachable', async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const selection = longExamples();
  for (const [width, height] of [[1440, 900], [760, 900], [390, 844], [375, 812]]) {
    await t.test(String(width), async () => withContractMockView(selection, async view => {
      const page = await browser.newPage({
        viewport: { width, height }, reducedMotion: 'reduce', colorScheme: width === 375 || width === 760 ? 'dark' : 'light',
      });
      page.setDefaultTimeout(15_000);
      const counts = { views: 0, consoleErrors: 0, pageErrors: 0, failed: 0, external: 0, sameOrigin: 0 };
      page.on('pageerror', () => counts.pageErrors++);
      page.on('console', message => { if (message.type() === 'error') counts.consoleErrors++; });
      page.on('requestfailed', () => counts.failed++);
      page.on('request', request => {
        const url = new URL(request.url());
        if (url.origin === view.origin) counts.sameOrigin++;
        else if (url.protocol !== 'data:') counts.external++;
      });
      const check = async label => {
        counts.views++;
        await inspect(page, label);
      };
      const button = name => page.getByRole('button', { name, exact: true });
      const back = () => button(width <= 820 ? '返回' : '返回对话').click();
      try {
        await page.goto(view.launchUrl());
        await page.locator('.org-pill__name').waitFor();
        await page.locator('.recents .ui-list-row').first().waitFor();
        await check('home');
        await assertTruncated(page.locator('.org-pill__name'), token);
        await assertTruncated(page.locator('.recents .ui-list-row__title').first(), cjk);
        await button('搜索').click();
        await page.locator('.chat-search__input').fill('组织');
        await page.locator('[data-search-conversation-id]').first().waitFor();
        await check('search');
        await page.keyboard.press('Escape');
        await button(/^通知/).first().click();
        await page.locator('.notifications-row').filter({ hasText: token }).first().waitFor();
        await check('notifications');
        await page.keyboard.press('Escape');
        await button('当前组织，点击切换').click();
        await assertTruncated(page.locator('.org-switcher__name').filter({ hasText: mixed }), mixed);
        await check('switcher');
        await button(/^管理 /).first().click();
        await page.locator('[data-page="org-manage"]').waitFor();
        await check('manage');
        await button('返回组织').click();
        await page.locator('.org-overview__name').waitFor();
        await page.getByRole('tab', { name: '文件' }).waitFor();
        await check('org');
        await page.getByRole('tab', { name: '文件' }).click();
        await page.locator('[data-org-section="files"] .ui-list-row').first().waitFor();
        await check('files');
        await page.locator('.ui-shell-page__header').getByRole('button', { name: '邀请成员' }).click();
        await check('invite');
        await button('生成邀请链接').click();
        const dialog = page.getByRole('dialog');
        await dialog.waitFor();
        await check('dialog');
        await dialog.getByRole('button', { name: '生成邀请链接' }).click();
        await dialog.locator('code').waitFor();
        await check('link');
        await dialog.getByRole('button', { name: '复制链接' }).click({ trial: true });
        await page.keyboard.press('Escape');
        await back();
        await button(/^设备/).first().click();
        await page.locator('.device-row').first().waitFor();
        await check('devices');
        await assertTruncated(page.locator('.device-row .ui-list-row__title').first(), token);
        await page.locator('.device-row button').first().click();
        await button('模型服务商').waitFor();
        await check('device');
        await button('模型服务商').click();
        await page.locator('.model-providers').getByText(token, { exact: true }).first().waitFor();
        await check('providers');
        await button('返回设备页').click();
        await button('平台接入').click();
        await page.locator('.platform-row__title').filter({ hasText: token }).first().waitFor();
        await check('platforms');
        await button('返回设备页').click();
        await back();
        await button('我的账号').click();
        await check('account');
        await button('用户设置').click();
        await page.locator('[data-shell-page="settings"]').waitFor();
        await button('更换头像').waitFor();
        await check('settings');
        await back();
        await button('新建').click();
        await page.getByRole('menuitem', { name: '通讯录' }).click();
        await page.locator('[data-contacts-group="agents"]').getByText(mixed, { exact: true }).waitFor();
        await page.locator('[data-contacts-group="local-users"] .ui-list-row').first().waitFor();
        await check('contacts');
        await button('创建 Agent').click({ trial: true });
        await button('新增本地用户').click({ trial: true });
        await page.locator('[data-contacts-group="agents"] .ui-list-row').filter({ hasText: 'worker' }).first().click();
        await page.getByRole('tab', { name: '资料库' }).click();
        await page.getByText(token + '.md', { exact: true }).waitFor();
        await check('library');
        await button('编辑').click();
        await page.getByRole('tab', { name: '成员', exact: true }).click();
        await check('editor');
        await page.locator('.agent-edit__group .ui-list-row').first().click();
        await check('harness');
        await page.locator('.member-model__trigger').click();
        await page.locator('.member-model__item').filter({ hasText: token }).first().waitFor();
        await check('model');
        await button('完成').click();
        await check('edited');
        await back();
        await button(/^动态/).first().click();
        await page.locator('.feed-card').filter({ hasText: mixed }).first().waitFor();
        await check('feed');
        await button('筛选').click({ trial: true });
        await back();
        await page.locator('.recents .ui-list-row').first().click();
        await page.locator('.chat-view__subject-name').waitFor();
        await page.locator('.chat-message__bubble').filter({ hasText: token }).first().waitFor();
        await check('chat');
        await button('打开对象面板').click();
        await page.locator('.chat-panel__member-row').filter({ hasText: mixed }).first().waitFor();
        await check('members');
        await button('编辑').click({ trial: true });
        await button('关闭面板').click();
        assert.equal(counts.consoleErrors + counts.pageErrors + counts.failed + counts.external, 0, JSON.stringify(counts));
      } finally {
        t.diagnostic(JSON.stringify({ width, ...counts }));
        await page.close();
      }
    }));
  }
});

import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { chromium } from 'playwright-core';
import { withOrgApp } from './acceptance/org/org-page.mjs';
import { withContractMockView } from './support/contract-mock-gui.mjs';
import { browserExecutable } from './support/browser.mjs';
import { openParityPage, parityUrl, startParityServers } from './support/dev-parity-browser.mjs';
import { inspectPopover, inspectSidebar } from './support/popover-browser.mjs';

test('notification contrast, keyboard focus and feedback motion follow the theme and OS preference', async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const contract = JSON.parse(readFileSync(new URL('../../contract/daemon-request/openapi.json', import.meta.url), 'utf8'));
  const link = contract.paths['/daemon/request/org.join.preview'].post['x-mobe-examples'].find(e => e.name === 'target').params.link;
  const cases = {
    'onboarding.status': 'first-run-recorded', 'notifications.list': 'three-kinds',
    'org.list': 'multi-org-with-sub-org', 'org.join.preview': 'target', 'org.join': 'all-steps-executed',
  };
  for (const [colorScheme, reducedMotion] of [['light', 'no-preference'], ['dark', 'reduce']]) {
    await withContractMockView({ cases }, async view => {
      const page = await browser.newPage({ colorScheme, reducedMotion, viewport: { width: 1440, height: 900 } });
      page.setDefaultTimeout(8000);
      const button = name => page.getByRole('button', { name, exact: true });
      await page.goto(view.launchUrl());
      const bell = page.getByRole('button', { name: /^通知，/ }).first();
      await bell.focus();
      await page.keyboard.press('Shift+Tab');
      await page.keyboard.press('Tab');
      const metrics = await bell.evaluate(el => {
        const blend = (color, base) => {
          const [r, g, b, alpha = 1] = color.match(/[\d.]+/g).map(Number);
          return [r, g, b].map((c, i) => alpha * c + (1 - alpha) * base[i]);
        };
        const luminance = rgb => {
          const [r, g, b] = rgb.map(c => c / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
          return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        const contrast = (color, base) => {
          const a = luminance(blend(color, base)), b = luminance(base);
          return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        };
        const background = node => node ? blend(getComputedStyle(node).backgroundColor, background(node.parentElement)) : [255, 255, 255];
        const badge = el.querySelector('.ui-icon-button__badge');
        const css = getComputedStyle(el);
        const { left, top, width, height } = el.getBoundingClientRect();
        return {
          theme: document.documentElement.dataset.theme,
          contrast: contrast(getComputedStyle(badge).color, background(badge)),
          ring: contrast(css.outlineColor, background(el.parentElement)),
          focused: el.matches(':focus-visible') && css.outlineWidth === '3px' && css.outlineStyle === 'solid',
          target: width >= 24 && height >= 24 && [2, width / 2, width - 2].every(x => el.contains(document.elementFromPoint(left + x, top + height / 2))),
        };
      });
      assert.equal(metrics.theme, colorScheme);
      assert.ok(metrics.contrast >= 4.5 && metrics.ring >= 3 && metrics.focused && metrics.target, JSON.stringify(metrics));
      await button('当前组织，点击切换').click();
      await button('加入或创建组织').click();
      await page.getByRole('tab', { name: '用邀请链接加入' }).click();
      await page.locator('input[type=password]').fill(link);
      await button('核对组织').click();
      await page.locator('.org-dialog__preview').waitFor();
      await page.evaluate(() => {
        window.toastAnimations = [];
        const observer = new MutationObserver(() => {
          const toast = document.querySelector('.toast');
          if (!toast) return;
          for (const animation of toast.getAnimations()) {
            const { duration } = animation.effect.getTiming();
            window.toastAnimations.push(duration);
            animation.pause();
            animation.currentTime = duration / 2;
          }
          window.midpoint = Number(getComputedStyle(toast).opacity);
          observer.disconnect();
        });
        observer.observe(document.body, { childList: true, subtree: true });
      });
      await button('确认加入').click();
      await page.locator('.toast').first().waitFor();
      assert.deepEqual(await page.evaluate(() => window.toastAnimations), reducedMotion === 'reduce' ? [] : [120]);
      const opacity = await page.evaluate(() => window.midpoint);
      assert.ok(reducedMotion === 'reduce' ? opacity === 1 : opacity > 0 && opacity < 1, `midpoint opacity ${opacity}`);
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await page.waitForFunction(() => [...document.querySelectorAll('.toast')].every(el => !el.getAnimations().length));
      assert.equal(await page.locator('.toast').first().evaluate(el => getComputedStyle(el).opacity), '1');
      await page.close();
    });
  }
});

async function switcherColumns(list) {
  await document.fonts.ready;
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const body = list.closest('.ui-popover-frame__body');
  const css = getComputedStyle(body);
  const left = body.getBoundingClientRect().left + parseFloat(css.paddingLeft);
  const right = body.getBoundingClientRect().right - parseFloat(css.paddingRight);
  const text = element => {
    const range = document.createRange();
    range.selectNodeContents(element);
    return range.getBoundingClientRect();
  };
  const fits = (box, content, bounds) => box.width >= 24 && box.height >= 24
    && box.left >= Math.max(left, bounds.left) && box.right <= Math.min(right, bounds.right)
    && content.width > 0 && box.left <= content.left && content.right <= box.right
    && box.top <= content.top && content.bottom <= box.bottom;
  const hits = el => {
    const { left: x, top: y, width: w, height: h } = el.getBoundingClientRect();
    return [2, w / 2, w - 2].every(dx => el.contains(document.elementFromPoint(x + dx, y + h / 2)));
  };
  return Array.from(list.children).filter(row => row.getBoundingClientRect().height > 0).map(row => {
    const bounds = row.getBoundingClientRect();
    const avatar = row.querySelector('.ui-avatar').getBoundingClientRect();
    const name = row.querySelector('.org-switcher__name');
    const title = text(name);
    const role = text(row.querySelector('.org-switcher__role'));
    const roster = row.querySelector('[aria-label^="组织名册 · "]');
    const gear = roster.querySelector('svg').getBoundingClientRect();
    const manage = row.querySelector('[aria-label^="管理 "]');
    const label = manage && text(manage.querySelector('.ui-button__label'));
    const target = roster.getBoundingClientRect();
    const button = manage?.getBoundingClientRect();
    const toggle = row.querySelector('[aria-expanded]');
    const toggleBox = toggle?.getBoundingClientRect();
    return {
      org: row.dataset.org, depth: row.dataset.depth, avatar: avatar.left, title: title.left, role: role.left,
      gear: gear.left, manage: label?.left, endInset: label && bounds.right - label.right,
      weight: Number(getComputedStyle(name).fontWeight), color: getComputedStyle(name).color,
      textFits: avatar.left >= left && avatar.right <= Math.min(title.left, role.left)
        && Math.max(title.right, role.right) <= target.left,
      actionsFit: fits(target, gear, bounds) && (!button || (target.right <= button.left && fits(button, label, bounds))),
      toggle: toggle && {
        name: toggle.getAttribute('aria-label'), expanded: toggle.getAttribute('aria-expanded'),
        controls: toggle.getAttribute('aria-controls') ?? '',
        fits: fits(toggleBox, toggle.querySelector('svg').getBoundingClientRect(), bounds)
          && toggleBox.right <= avatar.left && hits(toggle),
      },
    };
  });
}

test('organisation switcher discloses sub-organisations with aligned columns', { timeout: 180_000 }, async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const cases = { 'onboarding.status': 'first-run-recorded', 'org.list': 'multi-org-with-sub-org' };
  const problems = [];
  const checkColumns = (rows, where) => {
    for (const column of ['avatar', 'title', 'role', 'gear', 'manage']) {
      const starts = rows.map(row => row[column]).filter(x => x !== undefined);
      if (Math.max(...starts) - Math.min(...starts) > 1) problems.push({ where, column, starts });
    }
    for (const row of rows) {
      if (!row.textFits || !row.actionsFit || Math.abs(row.title - row.role) > 1
        || (row.manage !== undefined && row.endInset < 8)) problems.push({ where, row });
    }
  };
  const shot = async (page, where, state) => {
    if (!process.env.MOBE_ORG_TREE_SHOTS) return;
    await page.locator('.ui-popover-frame').screenshot({ path: `${process.env.MOBE_ORG_TREE_SHOTS}/${where}-${state}.png` });
  };
  for (const colorScheme of ['light', 'dark']) {
    for (const width of [1440, 760, 375, 320]) {
      await withContractMockView({ cases }, async view => {
        const where = `${colorScheme}-${width}`;
        const page = await browser.newPage({ colorScheme, viewport: { width, height: 900 }, reducedMotion: 'reduce' });
        page.setDefaultTimeout(8000);
        await page.goto(view.launchUrl());
        await page.getByRole('button', { name: '当前组织，点击切换' }).click();
        const list = page.locator('.org-switcher__list');
        await page.locator('.org-switcher__row').nth(2).waitFor();
        const initial = await list.evaluate(switcherColumns);
        assert.deepEqual(initial.map(row => [row.depth, row.manage !== undefined]), [['0', true], ['1', true], ['0', false]], where);
        checkColumns(initial, where + '-open');
        await shot(page, where, 'expanded');
        const [parent, child, sibling] = initial;
        assert.ok(parent.toggle, `${where}: parent has no disclosure`);
        assert.equal(child.toggle, null, `${where}: leaf child has a disclosure`);
        assert.equal(sibling.toggle, null, `${where}: leaf parent has a disclosure`);
        assert.equal(parent.toggle.expanded, 'true', where);
        assert.ok(parent.toggle.fits, `${where}: toggle target ${JSON.stringify(parent.toggle)}`);
        assert.match(parent.toggle.name, /子组织/);
        assert.ok(parent.weight > child.weight && parent.color !== child.color, `${where}: hierarchy ${JSON.stringify([parent, child])}`);
        const childId = await page.locator(`.org-switcher__row[data-org="${child.org}"]`).getAttribute('id');
        assert.ok(childId && parent.toggle.controls.split(' ').includes(childId), `${where}: aria-controls`);

        const toggle = page.locator(`.org-switcher__row[data-org="${parent.org}"] [aria-expanded]`);
        await page.locator(`.org-switcher__row[data-org="${parent.org}"] .org-switcher__select`).focus();
        await page.keyboard.press('Shift+Tab');
        const focus = await toggle.evaluate(el => {
          const css = getComputedStyle(el);
          return { active: document.activeElement === el, visible: el.matches(':focus-visible'), outline: css.outlineStyle, width: parseFloat(css.outlineWidth) };
        });
        assert.ok(focus.active && focus.visible && focus.outline !== 'none' && focus.width >= 2, `${where}: focus ${JSON.stringify(focus)}`);

        await toggle.click();
        const collapsed = await list.evaluate(switcherColumns);
        assert.deepEqual(collapsed.map(row => row.org), [parent.org, sibling.org], `${where}: collapse`);
        assert.equal(collapsed[0].toggle.expanded, 'false', where);
        assert.ok(await page.locator(`.org-switcher__row[data-org="${child.org}"]`).isHidden(), `${where}: child still painted`);
        assert.equal(collapsed[0].toggle.name, parent.toggle.name, `${where}: label must be stable`);
        checkColumns(collapsed, where + '-closed');
        await shot(page, where, 'collapsed');

        await toggle.focus();
        await page.keyboard.press('Enter');
        const reopened = await list.evaluate(switcherColumns);
        assert.deepEqual(reopened.map(row => row.org), initial.map(row => row.org), `${where}: expand`);
        assert.equal(reopened[0].toggle.expanded, 'true', where);
        checkColumns(reopened, where + '-reopened');

        await page.keyboard.press('Escape');
        await list.waitFor({ state: 'detached' });
        await page.close();
      });
    }
  }
  for (const width of [1440, 320]) {
    await withContractMockView({ cases: { ...cases, 'org.list': 'work-org-owner' } }, async view => {
      const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: 'reduce' });
      await page.goto(view.launchUrl());
      await page.getByRole('button', { name: '当前组织，点击切换' }).click();
      const list = page.locator('.org-switcher__list');
      await page.locator('.org-switcher__row').first().waitFor();
      const flat = await list.evaluate(switcherColumns);
      assert.equal(flat.length, 1);
      assert.equal(flat[0].toggle, null);
      checkColumns(flat, `flat-${width}`);
      assert.equal(await list.evaluate(el => el.querySelector('.org-switcher__row').children[0].classList.contains('org-switcher__select')), true);
      await page.close();
    });
  }
  assert.deepEqual(problems, []);
});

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

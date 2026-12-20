import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const triggers = {
  account: '我的账号',
  plus: '新建',
  bell: /^通知(?:，|$)/,
  devices: /^设备(?:：|$)/,
  org: '当前组织，点击切换',
  search: '搜索',
};

function measure(layer) {
  const surface = layer.matches('.app-popover') ? layer : layer.firstElementChild;
  const style = getComputedStyle(surface);
  const bounds = surface.getBoundingClientRect();
  const content = layer.querySelector('.ui-menu, .ui-popover-frame__body');
  const menu = content.matches('.ui-menu');
  const body = getComputedStyle(content);
  const token = name => style.getPropertyValue('--ui-' + name).trim();
  const length = name => Number.parseFloat(token(name));
  const radii = el => {
    const s = getComputedStyle(el);
    return [s.borderTopLeftRadius, s.borderTopRightRadius, s.borderBottomRightRadius, s.borderBottomLeftRadius].map(parseFloat);
  };
  const context = document.createElement('canvas').getContext('2d');
  function color(value) {
    context.clearRect(0, 0, 1, 1);
    context.fillStyle = value;
    context.fillRect(0, 0, 1, 1);
    return Array.from(context.getImageData(0, 0, 1, 1).data);
  }
  let opacity = 1;
  for (let el = surface; el; el = el.parentElement) opacity *= Number(getComputedStyle(el).opacity);
  function inset(el, edge) {
    const rect = el.getBoundingClientRect();
    return Math.abs(rect[edge] - bounds[edge]) - parseFloat(style.borderTopWidth);
  }
  const title = layer.querySelector('.notifications-popover__title');
  const all = layer.querySelector('.notifications-popover__header button');
  const action = layer.querySelector('.notifications-more button');
  const items = Array.from(layer.querySelectorAll(
    '[role="menuitem"], .ui-list-row, .notifications-row, .org-switcher__row, .org-switcher__select, .ui-state',
  ));
  const trigger = layer.parentElement.querySelector('[data-anchor-trigger] button').getBoundingClientRect();
  const accountText = Array.from(layer.querySelectorAll('.app-account-menu__who > span'));
  const first = layer.querySelector('[role="menuitem"]');
  const footer = layer.querySelector('.ui-popover-frame__footer');
  return {
    theme: document.documentElement.dataset.theme,
    surfaceOnLayer: surface === layer,
    background: color(style.backgroundColor),
    expectedBackground: color(token('surface')),
    opacity,
    shadow: style.boxShadow !== 'none',
    border: parseFloat(style.borderTopWidth),
    inViewport: bounds.top >= -0.5 && bounds.left >= -0.5 &&
      bounds.right <= innerWidth + 0.5 && bounds.bottom <= innerHeight + 0.5,
    bottomGap: innerHeight - bounds.bottom,
    triggerGap: Math.max(trigger.top - bounds.bottom, bounds.top - trigger.bottom),
    gapToken: length('popover-gap'),
    accountFits: accountText.every(el => {
      const text = getComputedStyle(el);
      return el.clientWidth > 0 && (el.scrollWidth <= el.clientWidth + 1 ||
        (text.overflowX === 'hidden' && text.textOverflow === 'ellipsis' && el.title === el.textContent));
    }),
    width: bounds.width,
    height: bounds.height,
    radius: radii(surface),
    radiusToken: length('popover-radius'),
    padding: [body.paddingTop, body.paddingRight, body.paddingBottom, body.paddingLeft].map(parseFloat),
    paddingToken: length('popover-padding'),
    footerPadding: footer && parseFloat(getComputedStyle(footer).paddingLeft),
    itemRadii: items.flatMap(radii),
    itemRadiusToken: length('menu-item-radius'),
    menu,
    itemInset: first && inset(first, 'left') + parseFloat(getComputedStyle(first).paddingLeft),
    itemInsetToken: length('menu-item-inset'),
    titleInset: title && inset(title, 'left'),
    allInset: all && inset(all, 'right'),
    actionInset: action && !layer.querySelector('.notifications-list') ? inset(action, 'bottom') : null,
    titleToken: length('popover-title-inset'),
    overflow: surface.scrollWidth - surface.clientWidth,
  };
}

export function violations(data, compact) {
  const problems = [];
  const check = (ok, message) => { if (!ok) problems.push(message); };
  const near = (value, expected) => Math.abs(value - expected) < 0.5;
  const { radius, radiusToken, paddingToken, itemRadiusToken } = data;
  check(data.surfaceOnLayer, 'missing shared surface');
  check(data.background[3] === 255 && data.opacity === 1, 'transparent');
  check(data.background.every((n, i) => n === data.expectedBackground[i]), 'theme surface');
  check(data.border > 0 && data.shadow, 'border or shadow');
  check(radiusToken > 0 && radius.every((r, i) => near(r, compact && i >= 2 ? 0 : radiusToken)), 'radius ' + radius);
  check(data.height >= 200 || Math.max(...radius) <= data.height / 4, 'radius exceeds quarter height');
  check(paddingToken > 0 && data.padding.every(p => near(p, paddingToken)), 'padding ' + data.padding);
  check(data.footerPadding === null || near(data.footerPadding, paddingToken), 'footer padding');
  const limit = Math.min(radius[0], radius[1]) - Math.max(...data.padding);
  check(itemRadiusToken > 0 && itemRadiusToken <= limit, 'inner radius budget');
  check(data.itemRadii.every(r => r <= limit && near(r, itemRadiusToken)), 'non-concentric items');
  check(!data.menu || data.itemInset === null || near(data.itemInset, data.itemInsetToken), 'menu inset');
  for (const key of ['titleInset', 'allInset', 'actionInset']) {
    check(data[key] === null || near(data[key], data.titleToken), key + ' ' + data[key]);
  }
  check(data.overflow <= 1, 'horizontal overflow');
  check(data.inViewport, 'outside viewport');
  check(data.accountFits, 'account text overflows');
  check(compact ? near(data.bottomGap, 0) : near(data.triggerGap, data.gapToken), 'anchor distance');
  return problems;
}

export async function inspectPopover(page, name, label, { unavailable = false, emptyNotifications = false, signedOut = false } = {}) {
  const sidebar = page.getByRole('navigation', { name: '侧栏' });
  const trigger = name === 'plus'
    ? sidebar.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: triggers[name], exact: true })
    : sidebar.getByRole('button', { name: triggers[name], exact: true });
  await trigger.press('Enter');
  const layer = sidebar.locator('.app-anchored__layer');
  await layer.locator('.ui-menu, .ui-popover-frame__body').waitFor();
  if (name === 'account' || name === 'plus') {
    const items = layer.getByRole('menuitem');
    if (signedOut) {
      await layer.getByRole('button', { name: '用户设置' }).waitFor();
      assert.deepEqual(await items.allTextContents(), ['通讯录']);
    } else {
      const first = items.first();
      await first.and(layer.locator(':focus-visible')).describe(label + ' first menu item with keyboard focus').waitFor();
      assert.ok(await first.evaluate(el => {
        const style = getComputedStyle(el);
        return el === document.activeElement && el.matches(':focus-visible')
          && style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0;
      }), label + ' needs a focus ring on its first item');
    }
  }
  if (name === 'org') await layer.getByRole('heading', { name: '你所在的组织' }).waitFor();
  if (name === 'bell') {
    await layer.getByRole('heading', { name: '通知' }).waitFor();
    await layer.getByRole('button', { name: '全部', exact: true }).waitFor();
    if (unavailable) await layer.getByRole('button', { name: '查看通知' }).waitFor();
    if (emptyNotifications) {
      await layer.getByText('暂无通知', { exact: true }).waitFor();
      assert.equal(await layer.getByRole('button', { name: '查看通知' }).count(), 0, label);
    }
  }
  await page.waitForFunction(el => el.getAnimations().length === 0, await layer.elementHandle());
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  const data = await layer.evaluate(measure);
  if (name === 'org') assert.notEqual(data.footerPadding, null, label);
  if (name === 'plus' || (name === 'account' && !signedOut)) assert.notEqual(data.itemInset, null, label);
  const problems = violations(data, page.viewportSize().width <= 820);
  if (name === 'bell') {
    assert.notEqual(data.titleInset, null, label);
    if (unavailable) assert.notEqual(data.actionInset, null, label);
  }
  const dir = process.env.MOBE_POPOVER_EVIDENCE_DIR;
  if (dir) {
    await mkdir(dir, { recursive: true });
    await page.screenshot({ path: join(dir, label + '.png'), animations: 'disabled' });
    await writeFile(join(dir, label + '.json'), JSON.stringify(data, null, 2) + '\n');
  }
  if (name === 'plus') {
    const items = layer.getByRole('menuitem');
    await page.keyboard.press('ArrowUp');
    assert.ok(await items.last().evaluate(el => el === document.activeElement), label);
    await page.keyboard.press('ArrowDown');
    assert.ok(await items.first().evaluate(el => el === document.activeElement), label);
  }
  await page.keyboard.press('Escape');
  await layer.waitFor({ state: 'hidden' });
  assert.ok(await trigger.evaluate(el => el === document.activeElement), label + ' lost focus');
  return problems.length ? [label + ': ' + problems.join(', ')] : [];
}

export async function inspectSidebar(page, entry, widths = [1440, 390], options = {}) {
  const problems = [];
  for (const width of widths) {
    await page.setViewportSize({ width, height: width <= 820 ? 844 : 900 });
    const sidebar = page.getByRole('navigation', { name: '侧栏' });
    await sidebar.getByRole('button', { name: '我的账号' }).waitFor();
    for (const theme of ['light', 'dark']) {
      const label = [entry, width, theme].join('-');
      const toggle = sidebar.getByRole('button', { name: theme === 'dark' ? '切换到深色' : '切换到浅色' });
      if (await toggle.isVisible()) await toggle.click();
      await page.locator('html[data-theme="' + theme + '"]').waitFor();
      for (const name of Object.keys(triggers)) {
        problems.push(...await inspectPopover(page, name, label + '-' + name, options));
      }
      if (width > 820) {
        await sidebar.getByRole('button', { name: '收起侧栏' }).click();
        problems.push(...await inspectPopover(page, 'bell', label + '-collapsed', options));
        await sidebar.getByRole('button', { name: '展开侧栏' }).click();
      }
    }
  }
  assert.deepEqual(problems, []);
}

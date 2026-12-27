import assert from 'node:assert/strict';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { withContractMockView } from './support/contract-mock-gui.mjs';
import { browserExecutable } from './support/browser.mjs';

const cases = {
  'onboarding.status': 'first-run-recorded', 'notifications.list': 'three-kinds', 'org.list': 'multi-org-with-sub-org',
};

function surface(layer) {
  const luminance = rgb => {
    const [r, g, b] = rgb.map(c => c / 255).map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const rgb = value => value.match(/[\d.]+/g).slice(0, 3).map(Number);
  const css = getComputedStyle(layer);
  const box = layer.getBoundingClientRect();
  const probe = document.createElement('div');
  probe.style.background = 'var(--ui-surface)';
  layer.append(probe);
  const expected = getComputedStyle(probe).backgroundColor;
  probe.remove();
  const label = layer.querySelector('.ui-menu__label, .notifications-popover__title');
  const contrast = label ? (() => {
    const [a, b] = [luminance(rgb(getComputedStyle(label).color)), luminance(rgb(css.backgroundColor))];
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  })() : null;
  const targets = [...layer.querySelectorAll('[role="menuitem"], .app-account-menu__settings, .notifications-popover__header .ui-button')]
    .map(el => {
      const r = el.getBoundingClientRect();
      return { name: el.getAttribute('aria-label') ?? el.textContent.trim(), width: r.width, height: r.height };
    });
  return {
    background: css.backgroundColor, expected, contrast, targets,
    left: box.left, right: box.right, bottom: box.bottom, top: box.top, width: box.width,
    viewport: [innerWidth, innerHeight], opacity: Number(css.opacity),
    focusInside: layer.contains(document.activeElement),
  };
}

function ownMotion(el) {
  const merged = new Map();
  for (const animation of el.getAnimations()) {
    const duration = animation.effect.getTiming().duration;
    const entry = merged.get(duration) ?? { duration, frames: [] };
    animation.effect.getKeyframes().forEach((frame, index) => {
      const parts = [frame.opacity, frame.transform].filter(value => value !== undefined).map(String);
      entry.frames[index] = [entry.frames[index], ...parts].filter(Boolean).join(' ');
    });
    merged.set(duration, entry);
  }
  return [...merged.values()];
}

test('account and notification surfaces: targets, colours, geometry, closing and focus', { timeout: 240_000 }, async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const problems = [];
  for (const colorScheme of ['light', 'dark']) {
    for (const width of [1440, 375, 320]) {
      await withContractMockView({ cases }, async view => {
        const where = `${colorScheme}-${width}`;
        const narrow = width <= 820;
        const minimum = narrow ? 44 : 40;
        const page = await browser.newPage({ colorScheme, reducedMotion: 'reduce', viewport: { width, height: narrow ? 760 : 900 } });
        page.setDefaultTimeout(8000);
        await page.goto(view.launchUrl());
        const sidebar = page.getByRole('navigation', { name: '侧栏' });
        const layer = sidebar.locator('.app-anchored__layer');
        for (const [name, trigger] of [
          ['account', sidebar.getByRole('button', { name: '我的账号' })],
          ['bell', sidebar.getByRole('button', { name: /^通知/ }).first()],
        ]) {
          await trigger.focus();
          await page.keyboard.press('Enter');
          await layer.locator('.ui-menu, .notifications-popover').first().waitFor();
          await page.evaluate(() => document.fonts.ready);
          const data = await layer.evaluate(surface);
          const label = `${where}-${name}`;
          if (data.background !== data.expected) problems.push({ label, background: data.background, expected: data.expected });
          if (!(data.contrast >= 4.5)) problems.push({ label, contrast: data.contrast });
          for (const target of data.targets) {
            if (target.height < minimum || target.width < 24) problems.push({ label, target });
          }
          if (data.targets.length === 0) problems.push({ label, targets: 'none measured' });
          if (!data.focusInside) problems.push({ label, focus: 'did not enter the surface' });
          if (narrow ? Math.abs(data.left) > 0.5 || Math.abs(data.width - width) > 0.5 || Math.abs(data.bottom - data.viewport[1]) > 0.5
            : data.left < 0 || data.right > width || data.top < 0 || data.bottom > data.viewport[1]) problems.push({ label, geometry: data });
          if (data.opacity !== 1) problems.push({ label, opacity: data.opacity });
          await page.keyboard.press('Escape');
          await layer.waitFor({ state: 'detached' });
          if (!(await trigger.evaluate(el => el === document.activeElement))) problems.push({ label, escape: 'focus not on trigger' });
          await trigger.click();
          await layer.first().waitFor();
          await page.mouse.click(width - 4, narrow ? 4 : 450);
          await layer.waitFor({ state: 'detached' });
        }
        const pill = page.getByRole('button', { name: '当前组织，点击切换' });
        await pill.click();
        await page.getByRole('button', { name: '加入或创建组织' }).click();
        const dialog = page.getByRole('dialog');
        await dialog.waitFor();
        await dialog.getByRole('tab', { name: '创建' }).click();
        const field = await dialog.evaluate(el => {
          const input = el.querySelector('.ui-field input');
          input.value = '跨部门协作与长期规划委员会第一工作小组'.repeat(6);
          const label = el.querySelector('.ui-field__label').getBoundingClientRect();
          const box = input.getBoundingClientRect();
          return { overflow: el.scrollWidth - el.clientWidth, alignment: Math.abs(label.left - box.left), right: box.right, dialogRight: el.getBoundingClientRect().right, inside: el.contains(document.activeElement) };
        });
        if (field.overflow > 1 || field.alignment > 1 || field.right > field.dialogRight || !field.inside) problems.push({ label: `${where}-dialog`, field });
        await page.keyboard.press('Escape');
        await dialog.waitFor({ state: 'detached' });
        if (!(await pill.evaluate(el => el === document.activeElement))) {
          problems.push({ label: `${where}-dialog`, escape: await page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.tagName) });
        }
        await page.close();
      });
    }
  }
  assert.deepEqual(problems, []);
});

test('popover, sheet and dialog enter and leave through the shared Motion presets', { timeout: 180_000 }, async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  for (const width of [1440, 375]) {
    await withContractMockView({ cases }, async view => {
      const where = `motion-${width}`;
      const page = await browser.newPage({ reducedMotion: 'no-preference', viewport: { width, height: width > 820 ? 900 : 760 } });
      page.setDefaultTimeout(8000);
      await page.goto(view.launchUrl());
      const sidebar = page.getByRole('navigation', { name: '侧栏' });
      const layer = sidebar.locator('.app-anchored__layer');
      const account = sidebar.getByRole('button', { name: '我的账号' });
      await account.click();
      await layer.waitFor();
      const entry = await layer.evaluate(ownMotion);
      const expected = width > 820 ? { duration: 180, frames: ['0 translateY(4px)', '1 none'] } : { duration: 260, frames: ['0 translateY(8px)', '1 none'] };
      assert.deepEqual(entry, [expected], `${where}: account entry ${JSON.stringify(entry)}`);
      await page.waitForFunction(el => el.getAnimations().length === 0, await layer.elementHandle());
      await page.keyboard.press('Escape');
      const exit = await layer.evaluate(el => ({ inert: el.inert, hidden: el.getAttribute('aria-hidden'), motion: el.getAnimations().map(a => [a.effect.getTiming().duration, a.effect.getKeyframes().map(k => String(k.opacity))]) }));
      assert.deepEqual(exit, { inert: true, hidden: 'true', motion: [[120, ['1', '0']]] }, `${where}: exit ${JSON.stringify(exit)}`);
      assert.ok(await account.evaluate(el => el === document.activeElement), `${where}: focus returns before the fade ends`);
      await layer.waitFor({ state: 'detached' });
      if (width > 820) {
        await sidebar.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: '新建', exact: true }).click();
        const plus = sidebar.locator('.app-anchored__layer');
        await plus.waitFor();
        assert.deepEqual(await plus.evaluate(ownMotion), [{ duration: 180, frames: ['0 translateY(-4px)', '1 none'] }], `${where}: dropdown`);
        await page.keyboard.press('Escape');
        await plus.waitFor({ state: 'detached' });
      }
      await page.getByRole('button', { name: '当前组织，点击切换' }).click();
      await page.getByRole('button', { name: '加入或创建组织' }).click();
      const dialogLayer = page.locator('.ui-dialog-layer');
      await dialogLayer.waitFor();
      assert.deepEqual(await dialogLayer.evaluate(ownMotion), [{ duration: 180, frames: ['0', '1'] }], `${where}: dialog`);
      await page.keyboard.press('Escape');
      await page.getByRole('dialog').waitFor({ state: 'detached' });
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await account.click();
      await layer.waitFor();
      assert.deepEqual(await layer.evaluate(el => [el.getAnimations().length, getComputedStyle(el).opacity]), [0, '1'], `${where}: reduced`);
      await page.keyboard.press('Escape');
      await layer.waitFor({ state: 'detached' });
      await page.close();
    });
  }
});

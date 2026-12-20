import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { ipcCall } from './acceptance/support/daemon.mjs';
import { withOrgApp } from './acceptance/org/org-page.mjs';
import { inspectPopover, inspectSidebar } from './support/popover-browser.mjs';

test('isolated daemon with local membership fixture covers both sides of the sheet breakpoint', { timeout: 240_000 }, async () => {
  const longName = 'layout'.repeat(6);
  await withOrgApp({
    prefix: 'panels-',
    mode: 'normal',
    daemonOptions: { membershipDouble: true },
    seed: daemon => ipcCall(daemon.socketPath, 'org.create', { name: longName, spaceId: randomUUID() }),
  }, async ({ app: { page, errors } }) => {
    const sidebar = page.getByRole('navigation', { name: '侧栏' });
    const account = sidebar.getByRole('button', { name: '我的账号' });
    await sidebar.getByRole('button', { name: '当前组织，点击切换' }).waitFor();
    await account.click();
    await sidebar.getByRole('menu', { name: '账号' }).getByText(longName, { exact: false }).waitFor();
    await page.getByRole('main').click({ position: { x: 10, y: 10 } });
    await sidebar.getByRole('menu', { name: '账号' }).waitFor({ state: 'hidden' });
    await inspectSidebar(page, 'daemon', [821, 820, 375], { emptyNotifications: true });

    await page.setViewportSize({ width: 375, height: 120 });
    await sidebar.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: '新建', exact: true }).press('Enter');
    const layer = sidebar.locator('.app-anchored__layer');
    const items = layer.getByRole('menuitem');
    await items.first().waitFor();
    await page.waitForFunction(el => el.getAnimations().length === 0, await layer.elementHandle());
    assert.ok(await layer.evaluate(el => el.scrollHeight > el.clientHeight && getComputedStyle(el).overflowY === 'auto'));
    await page.keyboard.press('ArrowUp');
    await items.last().evaluate(el => {
      if (el !== document.activeElement) throw new Error('last item did not receive focus');
      const box = el.getBoundingClientRect();
      if (box.bottom > innerHeight || box.top < 0) throw new Error('focused action is clipped');
    });
    await page.keyboard.press('Escape');
    await layer.waitFor({ state: 'hidden' });

    const viewport = { width: 720, height: 450 };
    await page.setViewportSize(viewport);
    const session = await page.context().newCDPSession(page);
    await session.send('Emulation.setDeviceMetricsOverride', { ...viewport, deviceScaleFactor: 2, mobile: false });
    assert.deepEqual(await page.evaluate(() => [innerWidth, innerHeight, devicePixelRatio]), [720, 450, 2]);
    assert.deepEqual(await inspectPopover(page, 'account', 'daemon-double-density-account'), []);
    assert.deepEqual(await inspectPopover(page, 'bell', 'daemon-double-density-bell', { emptyNotifications: true }), []);
    await sidebar.getByRole('button', { name: '搜索', exact: true }).press('Enter');
    await layer.getByRole('searchbox').fill('较长的搜索文本'.repeat(30));
    await layer.getByText('没有匹配的对话', { exact: true }).waitFor();
    assert.ok(await layer.evaluate(el => el.scrollWidth <= el.clientWidth));
    await page.keyboard.press('Escape');
    await layer.waitFor({ state: 'hidden' });
    assert.deepEqual(errors, []);
  });
});

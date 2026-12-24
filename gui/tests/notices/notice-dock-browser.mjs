/**
 * Decision record (#2881, 2026-12-25)
 * - Notices that stay until they are closed must not cover the chat composer, a phone's panel or a dialog. The check
 *   compares rectangles: a click passed through the old toasts, so hit testing could not see the defect.
 * - Every notice is raised the way a user raises it: a refused clipboard, a publish conflict (the one with an action),
 *   and the two refusals of the new-group form. Only the browser's clipboard is replaced.
 * - Problems are collected and asserted together, so a run on the old code reports the overlap itself. A view that
 *   stops half way is one more problem and does not hide the others.
 * - A phone keyboard is imitated by a shorter window. Real keyboards are not covered here.
 * - A notice in the narrow column beside a panel must not be squeezed to one character per line; its height shows that.
 * - MOBE_NOTICE_SHOTS names a folder that receives screenshots.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { browserExecutable } from '../support/browser.mjs';
import { withContractMockView } from '../support/contract-mock-gui.mjs';

const cases = {
  'onboarding.status': 'first-run-recorded', 'notifications.list': 'three-kinds', 'org.list': 'multi-org-with-sub-org',
  'agent.cell.update': 'revision-conflict',
};
const KEYBOARD = 336;
const VIEWS = [[1440, 900, 'light'], [1440, 900, 'dark'], [834, 1112, 'light'], [390, 844, 'light'], [390, 844, 'dark']];

function measure() {
  const box = element => {
    const { left, top, right, bottom } = element.getBoundingClientRect();
    return { left, top, right, bottom };
  };
  const all = selector => [...document.querySelectorAll(selector)].filter(element => element.getClientRects().length > 0).map(box);
  const dock = document.querySelector('.toast-dock') ?? document.querySelector('.toast-host');
  const clip = dock ? box(dock) : null;
  const toasts = all('.toast').map(toast => ({
    ...toast, top: Math.max(toast.top, clip.top), bottom: Math.min(toast.bottom, clip.bottom),
  })).filter(toast => toast.bottom - toast.top > 0.5);
  const newest = [...document.querySelectorAll('.toast')].find(element => element.textContent.includes('至少选择一位成员'));
  const main = box(document.querySelector('.app-main'));
  const clipped = button => ({ ...button, top: Math.max(button.top, main.top), bottom: Math.min(button.bottom, main.bottom) });
  const stream = document.querySelector('.chat-stream');
  return {
    view: { width: innerWidth, height: innerHeight }, dock: clip, toasts,
    count: document.querySelectorAll('.toast').length, newest: newest ? box(newest) : null,
    texts: [...document.querySelectorAll('.toast-text')].map(element => element.textContent),
    composer: all('.app-main .chat-composer-float__row'),
    controls: all('.app-main .chat-composer-float__row button'),
    panel: all('.app-panel'), dialog: all('.ui-dialog'), backdrop: all('.ui-dialog-backdrop'), mention: all('.chat-mention'),
    create: all('.group-new__actions button').map(clipped).filter(button => button.bottom - button.top > 0.5),
    overflow: stream ? stream.scrollHeight - stream.clientHeight : null, scrolled: stream?.scrollTop ?? null,
    fromBottom: stream ? stream.scrollHeight - stream.clientHeight - stream.scrollTop : null,
  };
}

const meets = (a, b) => a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
const inside = (box, view) => box.left >= -0.5 && box.top >= -0.5 && box.right <= view.width + 0.5 && box.bottom <= view.height + 0.5;

test('notices that stay never cover the composer, a panel or a dialog', { timeout: 300_000 }, async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const shots = process.env.MOBE_NOTICE_SHOTS;
  const problems = [];
  for (const [width, height, colorScheme] of VIEWS) {
    await withContractMockView({ cases }, async view => {
      const where = `${width}-${colorScheme}`;
      const phone = width <= 820;
      const page = await browser.newPage({ colorScheme, reducedMotion: 'reduce', viewport: { width, height } });
      page.setDefaultTimeout(8000);
      await page.addInitScript(() => {
        Object.defineProperty(navigator, 'clipboard', { value: { writeText: () => Promise.reject(new Error('refused')) } });
      });
      const button = name => page.getByRole('button', { name, exact: true });
      const settled = () => page.evaluate(() => document.fonts.ready.then(() => new Promise(done => {
        requestAnimationFrame(() => requestAnimationFrame(done));
      })));
      const look = async (name, covered) => {
        await settled();
        const data = await page.evaluate(measure);
        const label = `${where} ${name}`;
        if (data.toasts.length === 0) problems.push({ label, toasts: 'none measured' });
        for (const kind of covered) {
          if (data[kind].length === 0) problems.push({ label, [kind]: 'not measured' });
          for (const box of data[kind]) {
            const over = data.toasts.find(toast => meets(toast, box));
            if (over) problems.push({ label, covers: kind, toast: over, box });
          }
        }
        for (const box of [...data.composer, ...data.controls]) {
          if (covered.includes('composer') && !inside(box, data.view)) problems.push({ label, outside: box });
        }
        if (phone && data.dock.bottom - data.dock.top > data.view.height / 4 + 1) problems.push({ label, dock: data.dock });
        const { newest, dock } = data;
        const tall = data.toasts.find(toast => toast.bottom - toast.top > 120);
        if (tall) problems.push({ label, squeezed: tall });
        if (newest && (newest.top < dock.top - 0.5 || newest.bottom > dock.bottom + 0.5)) problems.push({ label, newestCut: newest, dock });
        if (shots) await page.screenshot({ path: `${shots}/${name}-${where}.png` });
        return data;
      };
      const stays = (name, now, before) => {
        const [a, b] = [now.composer[0], before.composer[0]];
        if (!a || !b || Math.abs(a.top - b.top) > 0.5 || Math.abs(a.bottom - b.bottom) > 0.5) {
          problems.push({ label: `${where} ${name}`, composerMoved: [b, a] });
        }
        if (now.fromBottom === null || now.fromBottom > 1) problems.push({ label: `${where} ${name}`, streamLeftBottom: now.fromBottom });
      };
      const openChat = async name => {
        const row = page.locator('.recents .ui-list-row').filter({ hasText: name }).last();
        const back = button('返回').first();
        for (let step = 0; phone && step < 3; step += 1) {
          await row.or(back).filter({ visible: true }).first().waitFor();
          if (await row.isVisible()) break;
          await back.click();
          await settled();
        }
        await row.click();
        await page.locator('.chat-view__subject-name').filter({ hasText: name }).waitFor();
        await page.locator('.chat-composer-float__row').waitFor();
        await settled();
      };
      const toast = text => page.locator('.toast').filter({ hasText: text });

      try {
        await page.goto(view.launchUrl());
        await openChat('release');
        const plain = await page.evaluate(measure);
        assert.equal(plain.count, 0);

        await openChat('worker');
        await button('打开对象面板').click();
        await button('复制工作目录').click();
        await toast('未能复制工作目录').waitFor();
        await look('panel', phone ? ['panel'] : ['panel', 'composer']);
        await button('编辑资料').click();
        const duty = page.getByLabel('职责');
        await duty.fill(`${await duty.inputValue()} 改动`);
        await button('检查并发布').click();
        await button('发布').click();
        const refresh = page.locator('.toast').getByRole('button', { name: '刷新', exact: true });
        await refresh.waitFor();
        await page.getByText('版本冲突', { exact: true }).waitFor();
        await refresh.click();
        await page.getByText('版本冲突', { exact: true }).waitFor({ state: 'detached' });
        await button('发布').waitFor();
        await openChat('worker');
        await look('action', ['composer', 'controls']);

        if (phone) await button('返回').first().click();
        await button('新建').first().click();
        await page.getByRole('menuitem', { name: '新建群聊' }).click();
        await button('创建群聊').click();
        await toast('先给群聊起个名字').waitFor();
        await button('创建群聊').click();
        await settled();
        assert.equal(await toast('先给群聊起个名字').count(), 1);
        await page.getByLabel('群聊名称').fill('发布');
        await button('创建群聊').click();
        await toast('至少选择一位成员').waitFor();
        await button('创建群聊').scrollIntoViewIfNeeded();
        await look('form', ['create']);

        await openChat('release');
        const several = await look('chat', ['composer', 'controls']);
        if (several.count !== 4) problems.push({ label: `${where} chat`, texts: several.texts });
        stays('chat', several, plain);
        if (phone) {
          await page.setViewportSize({ width, height: height - KEYBOARD });
          const typing = await look('keyboard', ['composer', 'controls']);
          if (typing.fromBottom > 1) problems.push({ label: `${where} keyboard`, streamLeftBottom: typing.fromBottom });
          await page.setViewportSize({ width, height });
        }
        const input = page.getByRole('textbox', { name: '发消息', exact: true });
        await input.fill('@');
        await page.locator('.chat-mention').waitFor();
        await look('mention', ['mention', 'composer']);
        await input.fill('');

        if (phone) await button('返回').first().click();
        await button('当前组织，点击切换').click();
        await button('加入或创建组织').click();
        await page.getByRole('dialog').waitFor();
        const modal = await look('dialog', ['dialog']);
        const backdrop = modal.backdrop[0];
        if (!backdrop || backdrop.bottom < height - 0.5 || backdrop.right < width - 0.5) problems.push({ label: `${where} dialog`, backdrop });
        await button('关闭提示').first().click();
        await page.waitForFunction(() => document.querySelectorAll('.toast').length === 3);
        assert.equal(await page.getByRole('dialog').count(), 1);
        await page.keyboard.press('Escape');
        await page.getByRole('dialog').waitFor({ state: 'detached' });

        if (phone) await openChat('release');
        for (let left = 2; left >= 0; left -= 1) {
          await button('关闭提示').first().click();
          await page.waitForFunction(count => document.querySelectorAll('.toast').length === count, left);
          await settled();
          stays(`closed to ${left}`, await page.evaluate(measure), plain);
        }

        await page.setViewportSize({ width, height: 600 });
        await button('打开对象面板').click();
        await button('编辑').click();
        await page.getByLabel('群聊名称').fill('');
        for (const place of ['bottom', 'top']) {
          await page.locator('.chat-stream').evaluate((stream, top) => { stream.scrollTop = top ? 0 : stream.scrollHeight; }, place === 'top');
          await settled();
          const before = await page.evaluate(measure);
          await button('保存').click();
          await toast('先给群聊起个名字').waitFor();
          await settled();
          const after = await page.evaluate(measure);
          const label = `${where} open chat at the ${place}`;
          if (!(before.overflow > 0)) problems.push({ label, overflow: before.overflow });
          if (place === 'bottom' ? after.fromBottom > 1 : after.scrolled !== 0) problems.push({ label, before, after });
          await button('关闭提示').click();
          await toast('先给群聊起个名字').waitFor({ state: 'detached' });
        }
      } catch (error) {
        problems.push({ label: where, stopped: error.message.split('\n').slice(0, 3).join(' ') });
        if (shots) await page.screenshot({ path: `${shots}/stopped-${where}.png` });
      }
      await page.close();
    });
  }
  assert.equal(problems.length, 0, problems.map(problem => JSON.stringify(problem)).join('\n'));
});

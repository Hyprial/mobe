/** F19.01. Both device setup choices, cancellation without registration, and an already bound stopped adapter. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { platformApproval } from './platform-approval.mjs';
import { agents } from './agent-setup.mjs';
import { binding, channel, sentinel } from './channel-fixture.mjs';
import { bar, button, product } from './journey.mjs';

await product('F19.01', async ({ check, block }) => {
  await agents(async ({ page, ipc, count, methods, fixture }) => {
    await button(bar(page), /^设备(?:：|$)/).click();
    await page.getByRole('list', { name: '设备列表' }).getByRole('button', { name: / 的设置$/ }).first().click();
    await page.getByText('平台接入', { exact: true }).first().click();
    const open = button(page, '添加平台接入');
    const modal = page.getByRole('dialog', { name: '添加平台接入' });
    const list = async () => (await ipc('adapter.list')).adapters;
    const baseline = await list();
    const blank = async () => {
      await open.click();
      await modal.waitFor();
      assert.match(await modal.innerText(), /飞书/);
      assert.ok(await modal.getByRole('radio', { name: '创建新应用' }).isChecked());
      assert.equal(await modal.locator('input[type=password]').count(), 0);
    };
    await check('action', async () => {
      await blank();
      await modal.locator('#platform-add-name').fill('new-connection');
      await button(modal, '取消').click();
      await modal.waitFor({ state: 'hidden' });
      await blank();
      await modal.getByRole('radio', { name: '使用已有应用' }).check();
      await modal.getByLabel('App ID', { exact: true }).fill('cli_isolated_only');
      const secret = modal.getByLabel('App Secret', { exact: true });
      await secret.fill(sentinel);
      assert.equal(await secret.getAttribute('type'), 'password');
      await page.keyboard.press('Escape');
      await modal.waitFor({ state: 'hidden' });
    });
    await check('outcome', async () => {
      const row = page.locator('.platform-row').filter({ hasText: channel });
      await row.locator('.platform-row__trigger').click();
      assert.match(await row.innerText(), /离线/);
      assert.ok((await row.innerText()).includes(fixture.agent.uri));
      assert.equal(baseline.length, 1);
      assert.equal(baseline[0].agent, fixture.agent.uri);
      assert.equal(baseline[0].processRunning, false);
      assert.equal(count('adapter.start'), 0);
      assert.equal(count('message.send'), 0);
      block('outcome', 'Stopped binding is synthetic. No tenant approval or external delivery.');
    });
    await check('recovery', async () => {
      await delay(500);
      assert.deepEqual(await list(), baseline);
      assert.equal(methods.filter(k => /^adapter\.(?:add|register|start|authorize|create|onboard\.begin|authorization\.begin)/.test(k)).length, 0);
      assert.equal(count('message.send'), 0);
      assert.ok(!await page.locator('body').evaluate((body, text) => body.innerHTML.includes(text), sentinel));
    });
  }, binding);
  await platformApproval(check);
});

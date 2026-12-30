import assert from 'node:assert/strict';
import { verifyConnection } from './support/credential-result.mjs';
import { waitFor } from '../support/home.mjs';
import { fixtureFor, receipt, run } from './support/runtime.mjs';

const { fixture } = fixtureFor('3179', ['user.provider.list', 'user.provider.catalog']);
const provider = 'mobe-e2e-local';

await run({
  'F16.04': ({ step, probe }) => fixture('main', async ({ views: [{ page, calls }], control }) => {
    const before = await control('access');
    const target = before.find(row => row.provider === provider);
    assert.equal(target.keys.length, 1);
    assert.equal(target.keys[0].enabled, true);
    await page.locator('.app-sidebar').getByRole('button', { name: /^设备(?:：|$)/ }).click();
    const here = page.getByRole('list', { name: '设备列表' }).getByRole('listitem')
      .filter({ has: page.getByText('当前', { exact: true }) });
    await here.getByRole('button', { name: / 的设置$/ }).click();
    await page.getByText('本机模型账号', { exact: true }).first().click();
    const consent = page.getByRole('button', { name: /^允许并(读取服务商|查看账号列表)$/ });
    const head = page.locator('.model-provider__head').filter({ hasText: provider });
    await waitFor(async () => await consent.isVisible() || await head.isVisible(), 'provider directory or consent');
    if (await consent.isVisible()) await consent.click();
    await head.click();
    const row = page.locator('.model-credential').filter({ has: page.getByRole('switch', { name: /mobe-e2e-local Key/ }) });
    const writes = [];
    page.on('request', request => {
      const method = new URL(request.url()).pathname.split('/daemon/request/')[1];
      if (/^(user\.provider\.(?!list$|catalog$)|message\.send$|conversations\.post$|agent\.cell\.update$)/.test(method)) {
        writes.push(method);
      }
    });
    const check = async () => {
      const since = calls.length;
      await row.locator('.model-credential__menu-wrap button').first().click();
      await page.getByRole('menuitem', { name: '检查账号连接' }).click();
      const { params, result } = await receipt(calls, 'user.provider.list', since);
      assert.deepEqual(params, { connectOnly: true });
      const current = result.providers.find(entry => entry.provider === provider);
      assert.equal(current.keys[0].keyId, target.keys[0].keyId);
    };
    const confirm = async () => {
      const status = row.getByRole('status').filter({ hasNotText: '正在核对账号' });
      await status.waitFor();
      verifyConnection(await status.innerText());
    };
    await step('action', check);
    await probe('outcome', confirm);
    await probe('recovery', async () => {
      await check();
      await confirm();
    });
    await step('read-only', async () => {
      assert.deepEqual(writes, []);
      assert.deepEqual(await control('access'), before);
    });
  }),
});

import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';
import { accounts, device, endpoint, fixture, providerRow } from './account-tools.mjs';

await run({
  'F16.01': ({ step }) => fixture('access', async ({ views: [{ page, calls }], info, control }) => {
    await step('action', async () => {
      await device(page);
      await button(page, '第三方依赖').click();
      const tools = page.getByRole('dialog', { name: '第三方依赖' });
      const rows = tools.locator('.device-tools__row');
      await rows.nth(4).waitFor();
      assert.deepEqual(await rows.locator('strong').allTextContents(), ['Magpie', 'Codex', 'Claude Code', 'Pi', 'Antigravity']);
      await button(tools, '返回当前设备').click();
    });
    const row = providerRow(page, info.provider);
    await step('outcome', async () => {
      await accounts(page);
      await row.waitFor();
      assert.equal(await row.count(), 1);
      const source = (await control('access')).find(p => p.provider === info.provider);
      assert.ok(source?.enabled && source.keys.some(k => k.enabled));
      await row.click();
      await page.getByRole('dialog').getByText(info.provider, { exact: true }).first().waitFor();
    });
    await step('failure', async () => {
      await page.route(endpoint('list'), route => route.abort('failed'));
      await page.reload({ waitUntil: 'domcontentloaded' });
      const failed = page.waitForEvent('requestfailed', request =>
        request.method() === 'POST' && request.url().endsWith('/daemon/request/user.provider.list'));
      const [, request] = await Promise.all([accounts(page, { failure: true }), failed]);
      assert.ok(request.failure());
      await page.getByText('读取失败，列表状态未知', { exact: true }).waitFor();
      assert.equal(await page.getByText(/暂无供应商|还没有模型账号/).count(), 0);
    });
    await step('recovery', async () => {
      await page.unroute(endpoint('list'));
      const since = calls.length;
      await button(page, '重新读取').first().click();
      const { result } = await receipt(calls, 'user.provider.list', since);
      assert.ok(result.providers.some(entry => entry.provider === info.provider));
      await row.waitFor();
      assert.equal(await row.count(), 1);
    });
  }),
});

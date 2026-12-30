import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { accounts, device, endpoint, fixture, providerRow } from './account-tools.mjs';

await run({
  'F16.01': ({ step }) => fixture('access', async ({ views: [{ page }], info, control }) => {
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
      await page.route(endpoint('list'), route => route.abort());
      await page.reload({ waitUntil: 'domcontentloaded' });
      await button(page, '重新读取').first().waitFor();
      assert.equal(await page.getByText(/暂无供应商|还没有模型账号/).count(), 0);
    });
    await step('recovery', async () => {
      await page.unroute(endpoint('list'));
      await button(page, '重新读取').first().click();
      await row.waitFor();
    });
  }),
});

import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';
import { accounts, fixture, providerRow } from './account-tools.mjs';

await run({
  'F16.10': ({ step }) => fixture('access', async ({ views: [{ page, calls }], info, control }) => {
    const id = 'local-product-probe';
    const name = '验收本地服务';
    const url = new URL(info.url);
    assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname));
    const dialog = page.getByRole('dialog', { name: '自定义供应商' });
    const base = dialog.getByLabel('Base URL');
    const save = button(dialog, '保存');
    const changed = () => calls.filter(c => c.method === 'user.provider.update');
    await step('action', async () => {
      await accounts(page);
      await button(page, '添加供应商').click();
      await button(page, '自定义供应商').click();
      await dialog.getByLabel('名称', { exact: true }).fill(name);
      await dialog.getByLabel('ID', { exact: true }).fill(id);
      await dialog.getByLabel('模型', { exact: true }).fill(info.model);
    });
    await step('invalid', async () => {
      for (const value of ['', 'https://user@invalid.test', info.url + '?key=value']) {
        await base.fill(value);
        await save.click();
        await dialog.getByRole('alert').waitFor();
        assert.equal(changed().length, 0);
        assert.equal(await dialog.getByLabel('ID', { exact: true }).inputValue(), id);
      }
    });
    await step('outcome', async () => {
      await base.fill(info.url);
      await save.click();
      const { params } = await receipt(calls, 'user.provider.update');
      assert.equal(params.provider, id);
      assert.equal(params.custom.baseUrl, info.url);
      assert.deepEqual(params.custom.models, [info.model]);
      await dialog.waitFor({ state: 'hidden' });
      assert.ok((await control('access')).some(entry => entry.provider === id));
    });
    await step('recovery', async () => {
      const since = calls.length;
      await page.reload({ waitUntil: 'domcontentloaded' });
      await accounts(page);
      const row = providerRow(page, name);
      await row.waitFor();
      const { result } = await receipt(calls, 'user.provider.catalog', since, true);
      const entry = result.directory.providers.find(p => p.provider === id);
      assert.equal(entry.name, name);
      assert.ok(entry.models.some(m => m.on && m.id === info.model));
      assert.match(await row.innerText(), /1 个模型/);
      await row.click();
      await page.getByRole('dialog').getByText(id, { exact: true }).waitFor();
      assert.equal(changed().length, 1);
    });
  }),
});

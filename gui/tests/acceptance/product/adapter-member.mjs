import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { edit, fixture, publish } from './edit-journey.mjs';

await run({
  'F17.10': ({ step }) => fixture('platform', async ({ views: [{ page, calls }], control }) => {
    const original = await control('cell');
    const name = 'e2e007-fake-lark-1';
    const bound = cell => cell.members.filter(m => m.role === 'adapter' &&
      cell.params['cell.members']?.[m.ref]?.adapter === name);
    const region = await edit(page, '平台接入');
    const add = button(region, '＋ 添加平台接入');
    const row = region.getByRole('button', { name: new RegExp(name) });
    const remove = async () => {
      await row.click();
      await button(page.getByRole('dialog'), '移除成员').click();
    };
    await step('occupied', async () => {
      assert.equal(bound(original).length, 1);
      await add.click();
      await page.getByText(/没有空闲的平台接入/).first().waitFor();
      assert.equal(await row.count(), 1);
    });
    await step('cancel', async () => {
      await remove();
      await button(region, '检查并发布').click();
      await button(page, '返回修改').click();
      assert.deepEqual(await control('cell'), original);
      assert.equal(calls.filter(c => c.method === 'agent.cell.update').length, 0);
    });
    await step('action', async () => {
      const saved = await publish(page, control);
      assert.equal(bound(saved).length, 0);
      assert.deepEqual(saved.members, original.members.filter(m => m.role !== 'adapter'));
    });
    await step('outcome', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await edit(page, '平台接入');
      assert.equal(await row.count(), 0);
      await add.click();
      const dialog = page.getByRole('dialog', { name: /^平台接入 / });
      await dialog.getByRole('combobox', { name: '接入', exact: true }).click();
      await page.getByRole('option', { name, exact: true }).click();
      await button(dialog, '完成').click();
      assert.equal(bound(await publish(page, control)).length, 1);
    });
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await edit(page, '平台接入');
      await row.waitFor();
      assert.equal(bound(await control('cell')).length, 1);
      assert.equal(calls.filter(c => c.method === 'agent.cell.update').length, 2);
    });
  }),
});

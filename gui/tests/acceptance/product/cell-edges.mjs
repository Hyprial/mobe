import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { edit, fixture, publish, verifyEdge } from './edit-journey.mjs';

await run({
  'F17.11': ({ step, probe }) => fixture('edges', async ({ views: [{ page }], control }) => {
    const original = await control('cell');
    const refs = original.members.filter(m => m.role === 'harness').map(m => m.ref);
    assert.equal(refs.length, 2);
    const [from, to] = refs;
    const region = await edit(page, '平台接入');
    const add = button(region, '＋ 添加连接');
    const dialog = page.getByRole('dialog', { name: '连接', exact: true });
    const done = button(dialog, '完成');
    const open = async label => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await edit(page, '平台接入');
      await region.getByRole('button', { name: new RegExp(label) }).click();
    };
    await step('action', async () => {
      await add.click();
      await dialog.getByRole('combobox', { name: '到', exact: true }).click();
      assert.equal(await page.getByRole('option', { name: from, exact: true }).count(), 0);
      await page.getByRole('option', { name: to, exact: true }).click();
      await done.click();
      verifyEdge(await publish(page, control), from, 'done', to);
    });
    await probe('duplicate', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await edit(page, '平台接入');
      await add.click();
      await done.click();
      await button(region, '检查并发布').click();
      const review = button(page, '发布');
      if (await review.isVisible() && await review.isEnabled()) await review.click();
      await page.getByText(/重复|相同的连接|连接已存在/).first().waitFor();
      verifyEdge(await control('cell'), from, 'done', to);
    });
    await step('outcome', async () => {
      await open('完成后交给');
      await dialog.getByRole('combobox', { name: '什么时候' }).click();
      await page.getByRole('option', { name: '需要帮助时问' }).click();
      await done.click();
      verifyEdge(await publish(page, control), from, 'ask', to);
    });
    await step('recovery', async () => {
      await open('需要帮助时问');
      await button(dialog, '删除连接').click();
      const saved = await publish(page, control);
      assert.deepEqual(saved.params['cell.connections'] ?? [], []);
      assert.deepEqual(saved.members, original.members);
      assert.equal(saved.params['cell.entry'], original.params['cell.entry']);
    });
  }),
});

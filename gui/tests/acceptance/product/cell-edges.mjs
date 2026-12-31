import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { duplicateDraft, edit, fixture, publish, verifyDuplicate, verifyEdge, verifyRejectedEdge } from './edit-journey.mjs';

await run({
  'F17.11': ({ step, probe }) => fixture('edges', async ({ views: [{ page, calls }], control }) => {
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
      await open('完成后交给');
      const before = await control('cell');
      const since = calls.length;
      await duplicateDraft(page, dialog, add);
      await button(region, '检查并发布').click();
      const review = button(page, '发布');
      await review.click();
      await page.locator('.toast-host').getByText('参数或 cell 结构未通过校验，修改未执行。', { exact: true }).waitFor();
      const writes = () => calls.slice(since).filter(call => call.method === 'agent.cell.update');
      await waitFor(() => writes()[0]?.answer, 'duplicate connection refusal');
      const [call] = writes();
      verifyDuplicate(call.params, from, to);
      const after = await control('cell');
      verifyRejectedEdge(before, after, call.answer);
      verifyEdge(after, from, 'done', to);
      assert.equal(writes().length, 1);
      await button(page, '返回修改').click();
      const duplicates = region.getByRole('button', { name: /需要帮助时问/ });
      await duplicates.nth(1).click();
      await button(dialog, '删除连接').click();
      await duplicates.first().click();
      await dialog.getByRole('combobox', { name: '什么时候' }).click();
      await page.getByRole('option', { name: '完成后交给', exact: true }).click();
      await done.click();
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

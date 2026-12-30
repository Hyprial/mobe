import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { edit, fixture, pickPi, verifyStaleModel } from './edit-journey.mjs';

await run({
  'F17.04': ({ step }) => fixture('editor', async ({ views: [{ page, calls }], control }) => {
    const region = await edit(page, '运行');
    const before = await control('model');
    const pick = async () => {
      await region.getByRole('button', { name: /默认 harness/ }).first().click();
      const dialog = page.getByRole('dialog').last();
      await pickPi(page, dialog);
      const choice = page.getByRole('button', { name: /mobe-e2e-local.*e2e-model/ });
      const consent = button(page, '允许并读取模型');
      await consent.or(choice).first().waitFor();
      if (await consent.isVisible()) await consent.click();
      await choice.click();
      await button(dialog, '完成').click();
    };
    await step('action', async () => {
      assert.equal(before.binding, null);
      await pick();
      await button(region, '检查并发布').click();
    });
    await step('cancel', async () => {
      await button(page, '返回修改').click();
      assert.equal((await control('model')).binding, null);
      assert.ok((await region.innerText()).includes('e2e-model'));
      assert.equal(calls.filter(c => c.method === 'agent.model.configure').length, 0);
    });
    await step('stale', async () => {
      await button(region, '检查并发布').click();
      assert.equal(await control('advance-revision'), before.cell.revision + 1);
      await button(page, '发布').click();
      const conflict = page.getByRole('alert').filter({ hasText: '版本冲突' });
      await conflict.waitFor();
      verifyStaleModel(before, await control('model'), calls);
      await button(conflict, '刷新').click();
      await conflict.waitFor({ state: 'hidden' });
      const back = button(page, '返回修改');
      if (await back.isVisible()) await back.click();
      await region.getByText(/e2e-model/).first().waitFor();
      verifyStaleModel(before, await control('model'), calls);
    });
    const saved = await step('outcome', async () => {
      await button(region, '检查并发布').click();
      await button(page, '发布').click();
      await waitFor(async () => (await control('model')).binding, 'model binding readback');
      const status = await control('model');
      assert.equal(status.agentId, before.agentId);
      assert.equal(status.member, before.member);
      assert.equal(status.binding.configuration.model, 'mobe-e2e-local/e2e-model');
      assert.equal(status.binding.configuration.harness, 'pi');
      return status.binding;
    });
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      const reopened = await edit(page, '运行');
      await reopened.getByText(/e2e-model/).first().waitFor();
      assert.deepEqual((await control('model')).binding, saved);
      const writes = calls.filter(c => c.method === 'agent.model.configure');
      assert.equal(writes.length, 1);
      assert.equal(writes[0].answer?.ok, true);
    });
  }),
});

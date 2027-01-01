import assert from 'node:assert/strict';
import { openTargetChat } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { addHarness, question, running, state } from './support/agents.mjs';
import { fixture } from './support/fixture-3179.mjs';
import { receipt, run } from './support/runtime.mjs';

await run({
  'F15.01': ({ step }) => fixture('fresh', async ({ views: [view], info, control }) => {
    const { page, calls } = view;
    const before = await state(control, info.main);
    const setup = page.getByRole('button', { name: /开始设置|选一个 harness/ });
    const starts = () => calls.filter(c => c.method === 'agent.start');
    await step('cancel', async () => {
      assert.ok(before.main && !running(before));
      const original = await control('cell');
      await openTargetChat(page, before.actor);
      await setup.click();
      await page.getByRole('button', { name: /^(取消|返回|返回对话)$/ }).first().click();
      await setup.waitFor();
      assert.equal((await control('cell')).revision, original.revision);
      assert.equal(starts().length, 0);
    });
    await step('action', async () => {
      await setup.click();
      await addHarness(page, true);
      await button(page, '检查并发布').click();
      await button(page, '保存并启动').click();
      await button(page, '允许并启动').click();
    });
    await step('outcome', async () => {
      const { params } = await receipt(calls, 'agent.start');
      assert.equal(params.name, before.agentId);
      assert.equal(params.harness, 'pi');
      await waitFor(async () => running(await state(control, info.main)), 'first startup', 60_000);
      await question(view, before);
    });
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await openTargetChat(page, before.actor);
      assert.equal(await setup.count(), 0);
      assert.equal((await state(control, info.main)).agentId, before.agentId);
      assert.equal(starts().length, 1);
    });
  }),
});

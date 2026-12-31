import assert from 'node:assert/strict';
import { edit, fixture, publish, tab, verifyLastMember, verifyRemoval, writes } from './support/agent-coverage.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';

await run({
  'F17.12': ({ step }) => fixture('handoff', async ({ info, views: [view], control }) => {
    const { page } = view;
    const before = await control('cell');
    const form = await edit(page);
    await tab(form, '运行');
    const remove = async label => {
      await form.getByText(label, { exact: true }).first().click();
      const dialog = page.getByRole('dialog').filter({ has: button(page, '移除成员') });
      await button(dialog, '移除成员').click();
      await dialog.waitFor({ state: 'hidden' });
    };
    await step('action', async () => {
      await remove('默认 harness');
      await button(form, '检查并发布').click();
      await form.getByText('－ 成员 ' + info.lead, { exact: true }).waitFor();
      await form.getByText('－ 连接', { exact: true }).waitFor();
      assert.equal(writes(view, 'agent.cell.update').length, 0);
    });
    await step('cancel', async () => {
      await button(form, '返回修改').click();
      await button(form, '放弃改动').click();
      await tab(form, '运行');
      await form.getByText('默认 harness', { exact: true }).first().waitFor();
      assert.deepEqual(await control('cell'), before);
    });
    const after = await step('outcome', async () => {
      await remove('默认 harness');
      const current = await publish(form, control, before);
      verifyRemoval(before, current, info.lead);
      return current;
    });
    await step('recovery', async () => {
      await page.reload();
      await edit(page);
      await tab(form, '运行');
      verifyRemoval(before, await control('cell'), info.lead);
      assert.equal(writes(view, 'agent.cell.update').length, 1);
    });
    await step('last-member', async () => {
      await remove('附加 harness · backup');
      const single = await publish(form, control, after);
      assert.deepEqual(single.members.filter(m => m.role === 'harness').map(m => m.ref), ['review']);
      await page.reload();
      await edit(page);
      await tab(form, '运行');
      await form.getByText(/^(默认 harness|附加 harness · .+)$/).first().click();
      const dialog = page.getByRole('dialog').last();
      await button(dialog, '完成').waitFor();
      const last = button(dialog, '移除成员');
      const since = view.calls.length;
      if (await last.isVisible() && await last.isEnabled()) {
        await last.click();
        await button(form, '检查并发布').click();
        const refusal = form.getByText(/至少.*(harness|工具|成员)/).or(
          page.locator('.toast-host').getByText(/至少.*(harness|工具|成员)|结构未通过校验/)).first();
        const submit = button(form, '发布');
        await refusal.or(submit).first().waitFor();
        if (!await refusal.isVisible() && await submit.isEnabled()) await submit.click();
        await refusal.waitFor();
      }
      verifyLastMember(single, await control('cell'), writes(view, 'agent.cell.update', since));
    });
  }),
});

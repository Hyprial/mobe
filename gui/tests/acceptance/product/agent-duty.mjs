/** F18.01. Save responsibility without sharing the device workspace. Check the persisted cell and reopen. */
import assert from 'node:assert/strict';
import { openContacts, chatPage } from '../support/browser.mjs';
import { button, product } from './journey.mjs';
import { chooseWorkspace } from './workspace-choice.mjs';
import { showsWorkspace } from './workspace-evidence.mjs';
import { agents, agentPanel, duty, edit, editor, name, tab, writeMethods } from './agent-setup.mjs';

await product('F18.01', async ({ check, block }) => {
  await agents(async ({ page, ipc, fixture: { agent }, count }) => {
    const current = async () => (await ipc('agent.cell.get', { name })).cell;
    const original = await current();
    const region = await editor(page);
    const input = region.getByRole('textbox', { name: /职责/ });
    const commit = async () => button(region, '检查并发布').click();
    const local = async () => {
      await tab(region, '运行').click();
      const run = region.getByRole('region', { name: '本机运行', exact: true });
      assert.ok(await run.evaluate(showsWorkspace, { cwd: agent.cwd }));
      assert.match(await region.innerText(), /只在这台机器上生效/);
    };
    await check('action', async () => {
      await local();
      await tab(region, '身份').click();
      await input.fill(duty);
      await commit();
      await button(page, '返回修改').click();
      assert.equal((await current()).revision, original.revision);
      await commit();
      const [saved] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/agent.cell.update')),
        button(page, '发布').click(),
      ]);
      assert.equal(saved.status(), 200);
      const after = await current();
      assert.equal(after.params.responsibility, duty);
      assert.equal(after.revision, original.revision + 1);
      assert.ok(!JSON.stringify(after.params).includes(agent.cwd));
    });
    await check('outcome', async () => {
      await button(region, '返回对话').click();
      await openContacts(page);
      await page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true }).click();
      const details = agentPanel(page);
      await details.getByText(duty, { exact: true }).waitFor();
      assert.ok(await details.evaluate(showsWorkspace, { cwd: agent.cwd, details: true }));
      await button(details, '编辑资料').click();
      await tab(edit(page), '身份').click();
      assert.equal(await input.inputValue(), duty);
    });
    await check('recovery', async () => {
      await local();
      await tab(region, '身份').click();
      await input.fill('撤销的改稿');
      await commit();
      await button(page, '返回修改').click();
      assert.equal((await current()).params.responsibility, duty);
      assert.equal(count('agent.cell.update'), 1);
      for (const key of writeMethods) assert.equal(count(key), 0);
      assert.equal(await chatPage(page).locator('article').filter({ hasText: agent.cwd }).count(), 0);
    });
  });
  await chooseWorkspace({ check, block });
});

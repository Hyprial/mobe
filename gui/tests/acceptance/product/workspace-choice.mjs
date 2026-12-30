import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { openContacts, openFromPlus } from '../support/browser.mjs';
import { CONNECTED_READY } from '../support/home.mjs';
import { button, desktop } from './journey.mjs';
import { duty, tab, writeMethods } from './agent-setup.mjs';

export async function chooseWorkspace({ check, block }) {
  await desktop({ options: { registryDouble: true } }, async ({ page, root, ipc, count }) => {
    const actor = 'workspace-helper';
    const cwd = join(root, 'private-workspace');
    const alternate = join(root, 'discard-workspace');
    for (const path of [cwd, alternate]) await mkdir(path, { mode: 0o700 });
    const directory = region => region.getByRole('textbox', { name: '工作目录', exact: true });
    const current = async () => {
      const matches = (await ipc('agent.list')).agents.filter(agent => agent.actor === actor);
      assert.equal(matches.length, 1);
      return matches[0];
    };
    let original;
    const local = async () => {
      const row = await current();
      assert.equal(row.agentId, original.agentId);
      assert.equal(row.cwd, cwd);
      const { cell } = await ipc('agent.cell.get', { name: actor });
      assert.equal(cell.params.responsibility, duty);
      for (const path of [cwd, alternate]) assert.ok(!JSON.stringify(cell.params).includes(path));
      for (const method of writeMethods) assert.equal(count(method), 0);
      assert.equal(count('agent.create'), 1);
      assert.equal(count('agent.cell.update'), 1);
    };
    const form = page.getByRole('region', { name: '编辑 ' + actor, exact: true });
    const reopen = async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await openContacts(page);
      await page.locator('[data-contacts-group="agents"]').getByText(actor, { exact: true }).click();
      const details = page.getByRole('complementary', { name: actor, exact: true });
      await details.getByText(duty, { exact: true }).waitFor();
      await button(details, '编辑资料').click();
      await tab(form, '身份').click();
      assert.equal(await form.getByRole('textbox', { name: /职责/ }).inputValue(), duty);
      await tab(form, '运行').click();
      const field = directory(form);
      if (await field.isVisible()) assert.equal(await field.inputValue(), cwd);
      else assert.equal(await form.getByText(cwd, { exact: true }).count(), 1);
      await local();
    };
    if (!await check('action', async () => {
      await openFromPlus(page, '创建 Agent', 'agent-create');
      const create = page.getByRole('region', { name: '创建 Agent', exact: true });
      await create.getByRole('textbox', { name: '名字', exact: true }).fill(actor);
      await create.getByRole('textbox', { name: /职责/ }).fill(duty);
      await tab(create, '运行').click();
      await directory(create).fill(cwd);
      const [response, saved] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/agent.create')),
        page.waitForResponse(r => r.url().endsWith('/agent.cell.update')),
        button(create, '创建').click(),
      ]);
      assert.equal(response.status(), 200);
      const { ok, result } = await response.json();
      assert.ok(ok && result.created && result.agent.agentId);
      assert.equal(saved.status(), 200);
      assert.equal((await saved.json()).ok, true);
      original = result.agent;
      await local();
    })) {
      block('outcome', 'No saved custom working directory');
      block('recovery', 'No saved custom working directory');
      return;
    }
    if (!await check('outcome', reopen)) {
      block('recovery', 'Could not reopen persisted Agent configuration');
      return;
    }
    await check('recovery', async () => {
      const field = directory(form);
      const editable = await field.count() === 1 && await field.isVisible() && await field.isEditable();
      console.log('F18.01 existing directory editable', editable);
      assert.ok(editable);
      await field.fill(alternate);
      assert.equal(await field.inputValue(), alternate);
      await button(form, '放弃改动').click();
      await button(form, '放弃改动').waitFor({ state: 'hidden' });
      if (await field.isVisible()) assert.equal(await field.inputValue(), cwd);
      await local();
      await reopen();
    });
  });
}

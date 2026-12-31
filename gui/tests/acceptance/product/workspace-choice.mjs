import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { openContacts, openFromPlus } from '../support/browser.mjs';
import { CONNECTED_READY } from '../support/home.mjs';
import { button, desktop } from './journey.mjs';
import { duty, tab, writeMethods } from './agent-setup.mjs';
import { discardWorkspace, readWorkspace } from './workspace-evidence.mjs';

export async function chooseWorkspace({ check, block }) {
  await desktop({ options: { registryDouble: true } }, async ({ page, root, ipc, count }) => {
    const actor = 'workspace-helper';
    const cwd = join(root, 'private-workspace');
    const alternate = join(root, 'discard-workspace');
    for (const path of [cwd, alternate]) await mkdir(path, { mode: 0o700 });
    const localRun = region => region.getByRole('region', { name: '本机运行', exact: true });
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
      assert.ok(await readWorkspace(form, cwd));
      await local();
    };
    if (!await check('action', async () => {
      await openFromPlus(page, '创建 Agent', 'agent-create');
      const create = page.getByRole('region', { name: '创建 Agent', exact: true });
      await create.getByRole('textbox', { name: '名字', exact: true }).fill(actor);
      await create.getByRole('textbox', { name: /职责/ }).fill(duty);
      await tab(create, '运行').click();
      const run = localRun(create);
      assert.equal(await run.count(), 1);
      const path = run.getByRole('textbox', { name: '工作目录', exact: true });
      assert.equal(await path.count(), 1);
      await path.fill(cwd);
      assert.ok(await readWorkspace(create, cwd));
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
      assert.ok(await discardWorkspace(form, cwd, alternate));
      await local();
      await reopen();
    });
  });
}

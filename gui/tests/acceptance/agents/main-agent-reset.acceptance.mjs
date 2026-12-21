// Decision record (#1502, 2026-12-21): the daemon creates the main Agent only for a home with a committed owner,
// so this daemon runs without the fixture's MOBE_USER_ID (S1: real launch paths never set it). The main Agent shows
// 重置 and no 删除; an ordinary Agent's reset goes through the real preview/reset pair and removes the harness it
// was given. The cell afterwards is what a fresh create gives (its own default member), so the check is on removal.
import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import { startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, driverEnabled, recordNotRun, withRoot } from '../support/home.mjs';

async function openAgent(page, name) {
  await openContacts(page);
  await page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true }).click();
  await page.getByRole('switch', { name: '启用' }).waitFor();
}

test('the main Agent can be reset but not deleted, and reset clears an Agent on the real daemon', { timeout: 120_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('main Agent reset', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('gu-main-', async (root) => {
    const daemon = await startRealDaemon(root, { env: { MOBE_USER_ID: undefined } });
    let browser;
    let gui;
    try {
      const ipc = (method, params) => ipcCall(daemon.socketPath, method, params);
      const main = (await ipc('agent.list', {})).agents.find((row) => row.main === true);
      assert.ok(main, 'the daemon created a main Agent');
      const name = 'worker';
      await ipc('agent.create', { name });
      const { cell } = await ipc('agent.cell.get', { name });
      await ipc('agent.cell.update', {
        name, expectedRevision: cell.revision, members: [{ ref: 'first', role: 'harness' }],
        params: { 'cell.members': { first: { kind: 'claude' } }, 'cell.entry': 'first' },
      });
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const errors = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();

      await openAgent(page, main.actor);
      await page.getByRole('button', { name: '重置' }).waitFor();
      assert.equal(await page.getByRole('button', { name: '删除 Agent' }).count(), 0);
      await page.getByRole('button', { name: '重置' }).click();
      const mainDialog = page.getByRole('dialog', { name: `重置 ${main.actor}` });
      await mainDialog.getByRole('list', { name: '会保留' }).getByText('主 Agent 标记').waitFor();
      await mainDialog.getByRole('button', { name: '取消' }).click();
      await page.reload();
      await page.locator(CONNECTED_READY).waitFor();

      await openAgent(page, name);
      await page.getByRole('button', { name: '删除 Agent' }).waitFor();
      await page.getByRole('button', { name: '重置' }).click();
      const dialog = page.getByRole('dialog', { name: `重置 ${name}` });
      const clears = dialog.getByRole('list', { name: '会清除' });
      await clears.waitFor();
      assert.deepEqual(await clears.getByRole('listitem').allInnerTexts(), ['harness', '模型', '工作目录', '启动参数']);
      assert.equal(await dialog.getByText('主 Agent 标记').count(), 0);
      await dialog.getByRole('button', { name: '重置' }).click();
      await page.getByText(`已重置 ${name}`).waitFor();
      const after = (await ipc('agent.cell.get', { name })).cell;
      assert.equal((after.members ?? []).some((member) => member.ref === 'first'), false);
      assert.notEqual(after.params?.['cell.entry'], 'first');
      assert.ok((await ipc('agent.list', {})).agents.some((row) => row.actor === main.actor && row.main === true));
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      if (gui) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
});

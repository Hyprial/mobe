import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import { startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, driverEnabled, recordNotRun, withRoot } from '../support/home.mjs';

async function openAgent(page, name, start = true) {
  await openContacts(page);
  await page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true }).click();
  if (start) await page.getByRole('switch', { name: '启用' }).click();
}

test('the real Agent panel checks the published member and an explicit Pi approval before dispatch', { timeout: 120_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('agent launch', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('gu-start-', async (root) => {
    const daemon = await startRealDaemon(root);
    let browser;
    let gui;
    try {
      const ipc = (method, params) => ipcCall(daemon.socketPath, method, params);
      await ipc('agent.create', { name: 'blank' });
      const name = 'duo';
      const { agent } = await ipc('agent.create', { name });
      const members = ['first', 'review'].map((ref) => ({ ref, role: 'harness' }));
      const update = async (entry) => {
        const { cell } = await ipc('agent.cell.get', { name });
        await ipc('agent.cell.update', {
          name, expectedRevision: cell.revision, members,
          params: {
            'cell.members': { first: { kind: 'claude' }, review: { kind: 'pi' } },
            ...(entry ? { 'cell.entry': entry } : {}),
          },
        });
      };
      await update(null);
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const errors = [];
      const starts = [];
      page.on('pageerror', (error) => errors.push(error.message));
      page.on('request', (request) => {
        if (new URL(request.url()).pathname.endsWith('/agent.start')) starts.push(request.postDataJSON());
      });
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();
      await openAgent(page, 'blank');
      await page.getByText(/给 harness 选好程序和模型/).waitFor();
      await page.reload();
      await page.locator(CONNECTED_READY).waitFor();
      await openAgent(page, name, false);
      await page.getByText('有 2 个 harness，请先选默认 harness').waitFor();
      assert.equal(await page.getByRole('switch', { name: '启用' }).isDisabled(), true);
      await update('review');
      await page.setViewportSize({ width: 390, height: 900 });
      await page.reload();
      await page.locator(CONNECTED_READY).waitFor();
      await openAgent(page, name);
      const dialog = page.getByRole('dialog', { name: '允许 Pi 在此目录运行？' });
      await dialog.waitFor();
      const decision = await dialog.innerText();
      assert.ok(decision.includes('review') && decision.includes(agent.cwd));
      await dialog.getByRole('button', { name: '取消启动' }).click();
      await page.getByText(/未授权 Pi 工作目录/).waitFor();
      await page.getByRole('switch', { name: '启用' }).click();
      await dialog.waitFor();
      await update('first');
      await dialog.getByRole('button', { name: '允许并启动' }).click();
      await page.getByText(/刷新后核对入口和模型/).waitFor();
      assert.deepEqual(starts, []);
      assert.equal((await ipc('agent.cell.get', { name })).cell.params['cell.entry'], 'first');
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      if (gui) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
});

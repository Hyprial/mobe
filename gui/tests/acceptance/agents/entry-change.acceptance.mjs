import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser, openContacts } from '../support/browser.mjs';
import { startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, driverEnabled, recordNotRun, withRoot } from '../support/home.mjs';

async function exercise(page, socketPath, name, withDuty) {
  const getCell = async () => (await ipcCall(socketPath, 'agent.cell.get', { name })).cell;
  const { created } = await ipcCall(socketPath, 'agent.create', { name });
  assert.equal(created, true);
  const members = ['alpha', 'bravo'].map((ref) => ({ ref, role: 'harness' }));
  await ipcCall(socketPath, 'agent.cell.update', {
    name, expectedRevision: (await getCell()).revision, members,
    params: { 'cell.members': { alpha: { kind: 'pi' }, bravo: { kind: 'pi' } } },
  });
  const base = await getCell();
  assert.equal(base.params['cell.entry'], undefined);

  const button = (name) => page.getByRole('button', { name, exact: true });
  const tab = (name) => page.getByRole('tab', { name, exact: true }).click();
  const harnessLabel = (ref) => `附加 harness · ${ref}`;
  const selectEntry = async (ref) => {
    await page.getByRole('combobox', { name: '入口成员' }).click();
    await page.getByRole('option', { name: harnessLabel(ref), exact: true }).click();
  };
  const updates = [];
  const isUpdate = (request) => new URL(request.url()).pathname.endsWith('/agent.cell.update');
  const observe = (request) => { if (isUpdate(request)) updates.push(request.postDataJSON()); };
  page.on('request', observe);
  const publish = async (entry, step) => {
    const response = page.waitForResponse((item) => isUpdate(item.request()));
    await button('发布').click();
    assert.equal((await response).status(), 200);
    await button('检查并发布').waitFor();
    assert.equal(updates.length, step);
    assert.equal(updates.at(-1).params['cell.entry'], entry);
    const saved = await getCell();
    assert.equal(saved.revision, base.revision + step);
    assert.equal(saved.params['cell.entry'], entry);
    if (withDuty) assert.equal(saved.params.responsibility, '核对回执');
  };

  await openContacts(page);
  await page.locator('[data-contacts-group="agents"]').getByText(name, { exact: true }).click();
  await button('编辑资料').click();
  await tab('运行');
  await selectEntry('alpha');
  if (withDuty) {
    await tab('身份');
    await page.getByRole('textbox', { name: /职责/ }).fill('核对回执');
  }
  await button('检查并发布').click();
  await button('返回修改').waitFor();
  assert.equal(await page.getByText('— → alpha', { exact: true }).count(), 1);
  assert.equal(await page.getByText('— → 核对回执', { exact: true }).count(), withDuty ? 1 : 0);
  await button('返回修改').click();
  assert.equal(updates.length, 0);
  assert.equal((await getCell()).revision, base.revision);
  await button('检查并发布').click();
  await publish('alpha', 1);
  await tab('运行');
  await selectEntry('bravo');
  await button('检查并发布').click();
  await page.getByText('alpha → bravo', { exact: true }).waitFor();
  await publish('bravo', 2);
  await button('检查并发布').click();
  await page.getByText('没有改动', { exact: true }).waitFor();
  assert.equal(await button('发布').count(), 0);
  assert.equal(updates.length, 2);
  if (withDuty) {
    await button('返回修改').click();
    await tab('运行');
    await selectEntry('alpha');
    await page.getByText(harnessLabel('bravo'), { exact: true }).click();
    await button('移除成员').click();
    await button('检查并发布').click();
    await page.getByText('－ 成员 bravo', { exact: true }).waitFor();
    assert.equal(await page.getByText('bravo → alpha', { exact: true }).count(), 1);
    await publish('alpha', 3);
    assert.deepEqual((await getCell()).members, [{ ref: 'alpha', role: 'harness' }]);
  }
  page.off('request', observe);
}

test('the Agent review and daemon agree on the first entry and subsequent changes', { timeout: 180_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('agent entry review', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-entry-', async (root) => {
    const daemon = await startRealDaemon(root);
    let gui;
    let browser;
    try {
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const errors = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();
      await exercise(page, daemon.socketPath, 'entryonly', false);
      await page.reload();
      await page.locator(CONNECTED_READY).waitFor();
      await page.setViewportSize({ width: 390, height: 900 });
      await exercise(page, daemon.socketPath, 'mixededit', true);
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      if (gui) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
});

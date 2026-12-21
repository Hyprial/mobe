/**
 * Decision record (G6 browser acceptance, shared Agent editor)
 * - Drop one real agent.create IPC response and use its URI to identify the created Agent on readback.
 * - Verify the recovery actions, abandon the draft, and check that refreshing contacts sends no second create.
 * - Opening contacts sends no agent.list of its own when the shared directory is current (#1544), so the readback
 *   checks the visible row and the URI in the last answer this page received, not a request caused by the click.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser, openContacts, openFromPlus } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, driverEnabled, exists, prepareRoot, recordNotRun, waitFor, withRoot } from '../support/home.mjs';

function requestFor(message, origin, method) {
  const url = new URL(message.url());
  return url.origin === origin && url.pathname === `/daemon/request/${method}`;
}

async function runCreateUnknownBrowser(gui, proxy, unique) {
  const browser = await launchBrowser();
  const creates = [];
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    page.setDefaultTimeout(20_000);
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('request', (request) => {
      if (requestFor(request, gui.origin, 'agent.create')) creates.push(request.postDataJSON());
    });
    let directory = null;
    page.on('response', async (response) => {
      if (!requestFor(response, gui.origin, 'agent.list') || response.status() !== 200) return;
      directory = (await response.json().catch(() => null))?.result ?? directory;
    });
    await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await waitFor(async () => !(await exists(gui.handoffPath)), 'consumed handoff removal', 10_000);

    await openFromPlus(page, '创建 Agent', 'agent-create');
    const editor = page.getByRole('region', { name: '创建 Agent', exact: true });
    const name = editor.getByRole('textbox', { name: '名字', exact: true });
    const submit = editor.getByRole('button', { name: '创建', exact: true });
    await name.fill(unique);
    await submit.click();
    const unknown = editor.getByRole('alert').filter({ hasText: '创建结果未知' });
    await unknown.waitFor();
    const retry = editor.getByRole('button', { name: '重试创建', exact: true });
    const discard = editor.getByRole('button', { name: '放弃草稿', exact: true });
    assert.equal(await retry.isEnabled(), true);
    assert.equal(await discard.isEnabled(), true);
    assert.equal(await submit.count(), 0);
    assert.equal(creates.length, 1);
    assert.equal(proxy.dropped.length, 1);
    const [dropped] = proxy.dropped;
    assert.equal(dropped.method, 'agent.create');
    assert.equal(dropped.response.result?.created, true);
    const uri = dropped.response.result.agent?.uri;
    assert.ok(typeof uri === 'string' && uri.startsWith('agent:'), 'the dropped receipt identifies the created Agent');

    const contact = page.locator('[data-contacts-group="agents"]').getByText(unique, { exact: true });
    const checkDirectory = async (open) => {
      await open();
      await contact.waitFor();
      await waitFor(() => directory?.agents.some((agent) => agent.actor === unique), 'the created Agent in agent.list', 10_000);
      const matches = directory.agents.filter((agent) => agent.actor === unique);
      assert.deepEqual(matches.map((agent) => agent.uri), [uri]);
    };
    await checkDirectory(() => editor.getByRole('button', { name: '去通讯录查看', exact: true }).click());
    await openFromPlus(page, '创建 Agent', 'agent-create');
    await unknown.waitFor();
    assert.equal(creates.length, 1);
    await discard.click();
    await name.waitFor();
    assert.equal(await name.inputValue(), '');
    assert.equal(await submit.isDisabled(), true);

    directory = null;
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await checkDirectory(() => openContacts(page));
    assert.deepEqual(creates.map((request) => request.name), [unique]);
    assert.deepEqual(errors, []);
    return uri;
  } finally {
    await browser.close();
  }
}

test('actual CLI real-daemon G6 drops one IPC response without retry', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli g6', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-cli-g6-', async (root) => {
    let daemon = null;
    let gui = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, { throughProxy: true });
      gui = await startActualGui({ root, driver: 'daemon' });
      const unique = `m1-cli-g6-${process.pid}-${Date.now()}`;
      const uri = await runCreateUnknownBrowser(gui, daemon.proxy, unique);
      const agents = await ipcCall(daemon.upstreamPath, 'agent.list', {});
      const matches = agents.agents.filter((agent) => agent.actor === unique);
      assert.deepEqual(matches.map((agent) => agent.uri), [uri]);
      const creates = daemon.proxy.posts.filter((entry) => entry.method === 'agent.create');
      assert.deepEqual(creates.map((entry) => entry.params.name), [unique]);
      assert.equal(daemon.proxy.dropped.length, 1);
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli g6 posts=${creates.length} dropped=${daemon.proxy.dropped.length} listed=${matches.length} readback=contacts+reload+ipc\n`);
    } finally {
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null && daemon.proxy !== null) await daemon.proxy.close();
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

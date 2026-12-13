import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { chatPage, launchBrowser, openTargetChat } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { REPO_ROOT, driverEnabled, recordNotRun, withRoot } from '../support/home.mjs';

const methods = [
  'feed.blocks.get', 'feed.blocks.like.set', 'feed.blocks.list',
  'feed.blocks.read', 'feed.blocks.ref.resolve', 'feed.blocks.related.list',
  'feed.blocks.replies.list', 'feed.blocks.save.set', 'feed.blocks.status',
  'feed.get', 'feed.like.set', 'feed.list', 'feed.publish', 'feed.read', 'feed.ref.resolve',
  'feed.related.list', 'feed.replies.list', 'feed.save.set', 'feed.status',
  'notifications.list', 'notifications.seen', 'notifications.status',
];
const served = [
  'feed.blocks.publish',
];
const family = /^(feed|notifications)\./;
const ref = 'mobe://gui14/feed/p.aaaaaaaaaaaaaaaaaaaaaaaaaa';

function checkCatalog(catalog) {
  const entries = catalog.methods.filter(({ name }) => family.test(name));
  assert.deepEqual(entries.filter(row => row.callable).map(row => row.name).sort(), served);
  const rows = entries.filter(row => !row.callable);
  assert.deepEqual(rows.map(({ name }) => name).sort(), methods);
  for (const row of rows) {
    assert.equal(row.state, 'unsupported', row.name);
    assert.equal(row.callable, false, row.name);
  }
  return rows;
}

async function checkEntries(page, width, height) {
  await page.setViewportSize({ width, height });
  const sidebar = page.locator('.app-sidebar');
  await sidebar.getByRole('button', { name: '新建', exact: true }).waitFor();
  await sidebar.getByRole('button', { name: '通知', exact: true }).click();
  await page.getByRole('button', { name: '查看通知' }).click();
  await page.getByText('通知暂不可用。', { exact: true }).first().waitFor();
  await page.keyboard.press('Escape');
  await sidebar.getByRole('button', { name: '动态', exact: true }).click();
  await page.getByRole('button', { name: '查看动态' }).click();
  await page.getByText('动态暂不可用。', { exact: true }).first().waitFor();
  await page.getByRole('button', { name: width <= 820 ? '返回' : '返回对话', exact: true }).first().click();
  await page.locator('[data-page="feed"]').waitFor({ state: 'detached' });
  assert.equal(await page.locator('[data-page="feed"], [data-page="notifications"]').count(), 0);
}

async function checkChatReference(page) {
  await openTargetChat(page, 'gui14-check');
  await chatPage(page).getByRole('textbox', { name: '发消息' }).fill(ref);
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/daemon/request/message.send'),
    page.getByRole('button', { name: '发送', exact: true }).click(),
  ]);
  assert.equal((await response.json()).ok, true);
  const row = chatPage(page).locator('.chat-message').filter({ hasText: ref });
  await row.first().waitFor();
  assert.equal(await chatPage(page).getByRole('button', { name: '分享到动态', exact: true }).count(), 0);
  const button = row.getByRole('button', { name: ref, exact: true }).first();
  await button.click();
  await page.getByRole('status').getByText('动态暂不可用。', { exact: true }).waitFor();
  await chatPage(page).getByRole('heading', { name: 'gui14-check', exact: true }).waitFor();
}

test('real daemon preserves unavailable feed and notification capabilities', { timeout: 180_000 }, async t => {
  if (!driverEnabled('daemon')) {
    recordNotRun('feed and notifications unavailable', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('gui14-', async root => {
    const daemon = await startRealDaemon(root, { env: { MOBE_USER_ID: undefined } });
    let gui;
    let browser;
    try {
      const catalog = await ipcCall(daemon.socketPath, 'daemon.catalog', {});
      const document = JSON.parse(await readFile(join(REPO_ROOT, 'contract/daemon-request/openapi.json'), 'utf8'));
      for (const row of checkCatalog(catalog)) {
        assert.equal(row.reason, 'DECLARED_ONLY', row.name);
        const operation = document.paths['/daemon/request/' + row.name].post;
        const example = operation['x-mobe-examples'].find(item => item.kind === 'success');
        await assert.rejects(ipcCall(daemon.socketPath, row.name, example.params), error => {
          const refusal = JSON.parse(error.message);
          assert.equal(refusal.code, 'METHOD_NOT_FOUND', row.name);
          assert.deepEqual(refusal.data, { method: row.name, reason: 'DECLARED_ONLY' });
          return true;
        });
      }
      const seed = await ipcCall(daemon.socketPath, 'agent.create', { name: 'gui14-check' });
      assert.equal(seed.created, true);
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage();
      page.setDefaultTimeout(15_000);
      const calls = [];
      const errors = [];
      page.on('pageerror', err => errors.push(err.message));
      page.on('request', request => {
        const url = new URL(request.url());
        if (url.origin === gui.origin && url.pathname.startsWith('/daemon/request/')) {
          const method = url.pathname.slice('/daemon/request/'.length);
          if (family.test(method)) calls.push(method);
        }
      });
      const [session] = await Promise.all([
        page.waitForResponse(r => r.url() === gui.origin + '/daemon/session' && r.ok()),
        page.goto(gui.launchUrl),
      ]);
      const payload = await session.json();
      assert.equal(payload.driver, 'daemon');
      assert.ok(payload.catalog.methods.some(row => row.name === 'message.send' && row.callable));
      assert.deepEqual(payload.catalog.methods.filter(row => family.test(row.name)).map(row => row.name).sort(), served);
      await checkEntries(page, 390, 844);
      await checkEntries(page, 1440, 900);
      await t.test('a feed reference explains its unavailability and keeps the conversation open', async () => {
        await checkChatReference(page);
      });
      assert.deepEqual(calls, []);
      assert.deepEqual(errors, []);
      t.diagnostic('22 declared-only IPC refusals; 0 browser feed or notification requests at desktop and phone widths');
      await browser.close();
      browser = undefined;
      await terminateGuiAndCheck(gui, { daemon });
    } finally {
      await browser?.close();
      if (gui?.child.exitCode === null) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
});

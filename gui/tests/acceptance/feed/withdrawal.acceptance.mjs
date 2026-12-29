import assert from 'node:assert/strict';
import test from 'node:test';
import { chatPage, launchBrowser, recentConversation } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, OWNER, driverEnabled, recordNotRun, withRoot } from '../support/home.mjs';

const text = '只在动态可见时续写';
const source = '跨页面下架复验';

async function openFeed(page) {
  if (page.viewportSize().width === 390) await chatPage(page).getByRole('button', { name: '返回', exact: true }).click();
  await page.locator('.app-sidebar').getByRole('button', { name: /^动态(?:，|$)/ }).click();
  const card = page.locator('[data-page="feed"] [data-block-key]').filter({ hasText: source });
  await card.waitFor();
  return card;
}

async function clickFor(page, gui, method, button) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === gui.origin + '/daemon/request/' + method),
    button.click(),
  ]);
  return response.json();
}

async function checkWithdrawal(t, width) {
  if (!driverEnabled('daemon')) return recordNotRun('feed withdrawal', 'daemon required');
  await withRoot('feed-withdraw-', async root => {
    const daemon = await startRealDaemon(root, { env: { MOBE_USER_ID: undefined } });
    let gui;
    let browser;
    try {
      const ipc = (method, params) => ipcCall(daemon.socketPath, method, params);
      const from = `user:${OWNER}`;
      const { agent } = await ipc('agent.create', { name: 'recap-helper' });
      const { conversationId } = await ipc('conversations.create', {
        from, title: '下架测试群', members: [agent.agentId], idempotencyKey: 'withdrawal-isolated-group',
      });
      const { messageId } = await ipc('conversations.post', {
        from, conversationId, kind: 'recap', message: source, summary: source, idempotencyKey: 'withdrawal-isolated-recap',
      });
      const history = () => ipc('conversations.history', { from, conversationId, mode: 'tail' });
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      page.setDefaultTimeout(12_000);
      const errors = [];
      page.on('pageerror', e => errors.push(e.name));
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();
      const group = recentConversation(page, conversationId);
      await group.click();
      const recap = chatPage(page).locator(`li[data-message-id="${messageId}"]`).getByRole('article', { name: 'Recap' });
      const publish = recap.getByRole('button', { name: '发布到动态', exact: true });
      const published = recap.getByText('已发布到动态', { exact: true });
      const result = await clickFor(page, gui, 'feed.blocks.publish', publish);
      assert.equal(result.result.published, true);
      await published.waitFor();
      const card = await openFeed(page);
      await card.getByRole('button', { name: '动态菜单', exact: true }).click();
      await card.getByRole('menuitem', { name: '下架', exact: true }).click();
      await page.getByRole('dialog').getByRole('button', { name: '取消', exact: true }).click();
      await card.getByRole('button', { name: '动态菜单', exact: true }).click();
      await card.getByRole('menuitem', { name: '下架', exact: true }).click();
      const confirm = page.getByRole('dialog').getByRole('button', { name: '确认下架', exact: true });
      const withdrawn = await clickFor(page, gui, 'feed.blocks.publish', confirm);
      assert.equal(withdrawn.result.published, false);
      await card.waitFor({ state: 'hidden' });
      const feed = page.locator('[data-page="feed"]');
      await feed.getByText('当前仅显示本机动态。', { exact: true }).waitFor();
      assert.equal(await feed.locator('[data-block-key]').count(), 0);
      assert.equal(await feed.getByText('暂无动态', { exact: true }).count(), 0);
      assert.equal(await feed.getByText('还没有动态。', { exact: true }).count(), 0);
      assert.equal((await history()).entries.find(entry => entry.messageId === messageId).published, false);
      if (width === 390) await page.getByRole('button', { name: '返回', exact: true }).click();
      await group.click();
      await recap.waitFor();
      await t.test('reopening the source conversation reflects unpublishing', async () => {
        await publish.waitFor({ timeout: 6_000 });
        assert.equal(await published.count(), 0);
        assert.equal(await recap.getByRole('button', { name: '查看动态' }).count(), 0);
      });
      const restored = await ipc('feed.blocks.publish', { from, conversationId, blockId: messageId, published: true });
      assert.equal(restored.published, true);
      const oldCard = await openFeed(page);
      await oldCard.getByRole('button', { name: /^评论/ }).click();
      const composer = oldCard.getByLabel('续写这段对话', { exact: true });
      await composer.fill(text);
      const removed = await ipc('feed.blocks.publish', { from, conversationId, blockId: messageId, published: false });
      assert.equal(removed.published, false);
      const before = await history();
      await t.test('a stale composer retains the draft without adding a group message', async () => {
        const response = await clickFor(page, gui, 'conversations.post', oldCard.getByRole('button', { name: '续写', exact: true }));
        const after = await history();
        t.diagnostic(JSON.stringify({ ok: response.ok, code: response.code, before: before.entries.length, after: after.entries.length }));
        assert.equal(response.ok, false);
        assert.equal(response.code, 'BLOCK_NOT_FOUND');
        await oldCard.getByText('动态已下架或不可见，未发送。', { exact: true }).waitFor();
        assert.equal(await composer.inputValue(), text);
        assert.deepEqual(after.entries, before.entries);
      });
      await t.test('the same recap remains quotable inside the group', async () => {
        const reply = await ipc('conversations.post', {
          from, conversationId, message: '群内引用', summary: '群内引用', replyTo: messageId,
          idempotencyKey: 'withdrawal-ordinary-group-reply',
        });
        const current = await history();
        assert.equal(current.entries.length, before.entries.length + 1);
        assert.equal(current.entries.find(row => row.messageId === reply.messageId).replyTo.messageId, messageId);
      });
      assert.deepEqual(errors, []);
      await browser.close();
      browser = undefined;
      await terminateGuiAndCheck(gui, { daemon });
    } finally {
      await browser?.close();
      if (gui?.child.exitCode === null) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
}

for (const width of [1440, 390]) {
  test(`withdrawal updates the group and prevents stale feed replies at ${width}px`, { timeout: 150_000 },
    t => checkWithdrawal(t, width));
}

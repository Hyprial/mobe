import assert from 'node:assert/strict';
import test from 'node:test';
import { chatPage, evictGuiSession, launchBrowser, openChatPage, openTargetChat, recentConversation, returnToForeground } from '../support/browser.mjs';
import { startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { OWNER, prepareRoot, withRoot } from '../support/home.mjs';

async function checkDrafts(width) {
  await withRoot('mobe-recap-draft-', async root => {
    let daemon, gui, browser;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root);
      const ipc = (method, params) => ipcCall(daemon.socketPath, method, params);
      const names = ['draft-one', 'draft-two'];
      for (const name of names) assert.equal((await ipc('agent.create', { name })).created, true);
      const { targets } = await ipc('targets', { kind: 'agent' });
      const members = names.map(name => targets.find(row => row.displayName === name)?.agentId);
      assert.ok(members.every(Boolean));
      const from = `user:${OWNER}`;
      const group = await ipc('conversations.create', {
        from, title: '草稿测试群', members, idempotencyKey: 'recap-draft-test-create',
      });
      assert.ok(group.conversationId);
      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 180_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      page.setDefaultTimeout(10_000);
      const errors = [];
      const writes = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('request', request => {
        const method = request.url().split('/').pop();
        if (method === 'message.send' || method === 'conversations.post') writes.push(method);
      });
      const isHandshake = response => response.url() === `${gui.origin}/daemon/session` && response.ok();
      const opened = page.waitForResponse(isHandshake);
      await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
      const initial = await (await opened).json();
      await page.locator('.app-frame').waitFor();
      if (width > 390) await openChatPage(page);
      const chat = chatPage(page);
      const role = (kind, name) => chat.getByRole(kind, { name, exact: true });
      const mode = role('button', '发小结');
      const tags = role('textbox', '小结标签');
      const text = role('textbox', '发消息');
      const back = async () => {
        if (width === 390) await role('button', '返回').click();
      };
      const openGroup = async () => {
        await back();
        await recentConversation(page, group.conversationId).click();
        await role('heading', '草稿测试群').waitFor();
      };
      const compose = async (body, label) => {
        assert.equal(await text.inputValue(), '');
        assert.equal(await mode.getAttribute('aria-pressed'), 'false');
        await mode.click();
        await tags.fill(label);
        await text.fill(body);
      };
      const send = async (method, body, label) => {
        assert.equal(await text.inputValue(), body);
        assert.equal(await mode.getAttribute('aria-pressed'), 'true');
        assert.equal(await tags.inputValue(), label);
        const [response] = await Promise.all([
          page.waitForResponse(r => r.url() === gui.origin + '/daemon/request/' + method),
          role('button', '发送').click(),
        ]);
        assert.equal(response.status(), 200);
        const { result } = await response.json();
        assert.ok(result.messageId);
        await chat.locator('li[data-message-id="' + result.messageId + '"]').getByText(body, { exact: true }).waitFor();
        assert.equal(await mode.getAttribute('aria-pressed'), 'false');
        assert.equal(await text.inputValue(), '');
        let conversationId = group.conversationId;
        if (method === 'message.send') {
          const listed = await ipc('conversations.list', { from });
          const head = listed.conversations.find(row => row.legacyConversationId === result.conversationId
            || row.conversationId === result.conversationId);
          assert.ok(head);
          conversationId = head.conversationId;
        } else {
          assert.equal(result.conversationId, group.conversationId);
        }
        const history = await ipc('conversations.history', { from, conversationId, mode: 'tail' });
        const row = history.entries.find(item => item.messageId === result.messageId);
        assert.equal(row?.message, body);
        assert.equal(row.kind, 'recap');
        assert.deepEqual(row.tags, label.split(', '));
      };
      await openTargetChat(page, names[0]);
      await compose('单聊备忘', 'design, one');
      await openGroup();
      await compose('群聊备忘', 'release, two');
      const original = await text.elementHandle();
      await evictGuiSession(page, gui.origin, initial);
      const refreshed = page.waitForResponse(isHandshake);
      await returnToForeground(page);
      assert.notEqual((await (await refreshed).json()).generation, initial.generation);
      assert.equal(await original.evaluate(node => node.isConnected), true, 'the active composer was not remounted');
      assert.equal(await text.inputValue(), '群聊备忘');
      assert.equal(await tags.inputValue(), 'release, two');
      await back();
      await openTargetChat(page, names[0]);
      assert.deepEqual(writes, []);
      await send('message.send', '单聊备忘', 'design, one');
      await openGroup();
      await send('conversations.post', '群聊备忘', 'release, two');
      assert.deepEqual(writes, ['message.send', 'conversations.post']);
      assert.deepEqual(errors, []);
    } finally {
      await browser?.close();
      if (gui) await stopChild(gui.child);
      if (daemon) await stopChild(daemon.child);
    }
  });
}

for (const width of [1440, 390]) {
  test(`direct and group drafts survive same-tab eviction at ${width}px`, { timeout: 120_000 }, () => checkDrafts(width));
}

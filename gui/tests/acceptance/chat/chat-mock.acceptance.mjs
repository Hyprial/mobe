/**
 * Decision record (G1/S1/S4/#1286 browser acceptance, 2026-11-18..2026-12-18)
 * - Drives Contract Mock `success` chat workspace: selects `worker`, waits
 *   for `hello`, asserts `message.history` is never called, verifies
 *   `daemon.subscribe` tracks the active document scope, verifies silence
 *   triggers zero `conversations.history` reads, and verifies foreground
 *   visibility recovery reconciles history without duplicate sends.
 * - Accepts Contract Mock echo responses directly when `operationId` matches
 *   the caller's `idempotencyKey`; keeps recovery-row / key-lookup /
 *   key-retention assertions for non-echo responses.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import {
  captureChatLayout,
  chatPage,
  isEventStreamResponse,
  launchBrowser,
  openChatPage,
  recentConversation,
  returnToForeground,
} from '../support/browser.mjs';
import {
  startActualGui,
  stopChild,
  terminateGuiAndCheck,
} from '../support/cli.mjs';
import {
  CONNECTED_READY,
  delay,
  driverEnabled,
  exists,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

async function runChatMockBrowser(handoffPath, launchUrl, origin) {
  const browser = await launchBrowser();
  const posts = [];
  const receipts = [];
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    page.setDefaultTimeout(20_000);
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
      posts.push({
        atMs: Date.now(),
        method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)),
        body: request.postData() ?? '',
      });
    });
    page.on('response', (response) => {
      const url = new URL(response.url());
      if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
      if (isEventStreamResponse(response)) return;
      receipts.push(response.json().then((body) => ({
        method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)), body,
      })).catch(() => null));
    });
    await page.goto(launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await waitFor(async () => !(await exists(handoffPath)), 'consumed handoff removal', 10_000);
    await openChatPage(page);
    await captureChatLayout(page, 'contract-mock-success');
    await waitFor(async () => {
      const settled = (await Promise.all(receipts)).filter(Boolean);
      return settled.filter((entry) => entry.method === 'message.query').length >= 2;
    }, 'both message.query receipts', 10_000);
    await recentConversation(page, 'c.defaultconversationaaaaaaa').click();
    const chat = chatPage(page);
    await chat.getByText('hello', { exact: true }).waitFor();
    await captureChatLayout(page, 'contract-mock-selected');
    const subject = chat.getByRole('button', { name: '打开对象面板' });
    for (const width of [1366, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await subject.waitFor();
      const bounds = await subject.evaluate(button => {
        const avatar = button.querySelector('.ui-avatar').getBoundingClientRect();
        const name = button.querySelector('.chat-view__subject-name').getBoundingClientRect();
        return {
          appearance: getComputedStyle(button).appearance,
          gap: Math.round(name.left - avatar.right),
          offset: Math.round(Math.abs(name.top + name.height / 2 - avatar.top - avatar.height / 2)),
          overflow: document.documentElement.scrollWidth - innerWidth,
        };
      });
      assert.deepEqual(bounds, { appearance: 'none', gap: 8, offset: 0, overflow: 0 });
    }
    await page.setViewportSize({ width: 1366, height: 900 });
    const composer = chat.getByRole('textbox', { name: '发消息', exact: true });
    await composer.focus();
    const focused = await page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? null);
    await composer.fill('browser hello');
    const sendResponsePromise = page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.origin === origin && url.pathname === '/daemon/request/message.send';
    });
    await page.getByRole('button', { name: '发送' }).click();
    const sendResponse = await sendResponsePromise;
    assert.equal(sendResponse.status(), 200);
    const sendBody = await sendResponse.json();
    assert.equal(sendBody.ok, true);
    const sentOperationKey = JSON.parse(
      posts.find((entry) => entry.method === 'message.send').body,
    ).idempotencyKey;
    assert.equal(typeof sentOperationKey, 'string');
    const sendAccepted = sendBody.result?.operationId === sentOperationKey;
    const recoveryRow = chat.getByRole('status').filter({ has: chat.getByRole('button', { name: '查询原消息结果' }) });
    const lookupButton = recoveryRow.getByRole('button', { name: '查询原消息结果' });
    const abandonButton = recoveryRow.getByRole('button', { name: '放弃该操作键' });
    let keyAfterSend = null;
    let keyAfterLookup = null;
    let lookupOutcome = 'not-needed';
    if (sendAccepted) {
      const receiptId = sendBody.result.messageId;
      assert.ok(receiptId);
      const history = (await Promise.all(receipts)).filter(Boolean).find(entry => entry.method === 'conversations.history');
      const recorded = history.body.result.entries.find(row => row.messageId === receiptId);
      const row = chat.locator(`li[data-message-id="${receiptId}"]`);
      await row.getByText(recorded?.message ?? 'browser hello', { exact: true }).waitFor();
      assert.equal(await row.count(), 1);
      assert.equal(await chat.locator('.chat-message__delivery--pending').count(), 0);
      await waitFor(async () => (await composer.inputValue()) === '', 'composer cleared after accepted send', 10_000);
      await waitFor(async () => (await recoveryRow.count()) === 0, 'recovery row absent after accepted send', 10_000);
      assert.equal(await page.evaluate(() => sessionStorage.getItem('mobe.gui.chat.send.operationKey')), null);
    } else {
      await recoveryRow.waitFor();
      await lookupButton.waitFor();
      await abandonButton.waitFor();
      await delay(300);
      keyAfterSend = await page.evaluate(() => sessionStorage.getItem('mobe.gui.chat.send.operationKey'));
      assert.equal(typeof keyAfterSend, 'string');
      const lookupResponsePromise = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return url.origin === origin && url.pathname === '/daemon/request/message.send.key_lookup';
      });
      await lookupButton.click();
      const lookupResponse = await lookupResponsePromise;
      assert.equal(lookupResponse.status(), 200);
      const lookupBody = await lookupResponse.json();
      assert.equal(lookupBody.ok, true);
      await delay(300);
      keyAfterLookup = await page.evaluate(() => sessionStorage.getItem('mobe.gui.chat.send.operationKey'));
      const lookupAccepted = lookupBody.result?.status === 'accepted'
        && lookupBody.result?.commandId === keyAfterSend;
      lookupOutcome = lookupAccepted ? 'accepted' : 'unknown';
      if (lookupAccepted) {
        await waitFor(async () => (await recoveryRow.count()) === 0, 'recovery row cleared after accepted lookup', 10_000);
        assert.equal(keyAfterLookup, null);
      } else {
        await recoveryRow.waitFor();
        await lookupButton.waitFor();
        await abandonButton.waitFor();
        const recoveryText = (await recoveryRow.locator('span').first().innerText()).trim();
        assert.ok(recoveryText.length > 0);
        assert.equal(recoveryText.includes('消息已提交'), false);
        assert.equal(recoveryText.includes('已有持久发送记录'), false);
        assert.equal(keyAfterLookup, keyAfterSend);
      }
    }
    assert.equal(posts.filter((entry) => entry.method === 'message.send').length, 1);
    assert.equal(posts.filter((entry) => entry.method === 'message.send.key_lookup').length, sendAccepted ? 0 : 1);
    const resolved = (await Promise.all(receipts)).filter(Boolean);
    const query = resolved.filter((entry) => entry.method === 'message.query');
    assert.equal(query.length, 2);
    assert.deepEqual(query.map((entry) => entry.body.result.view).sort(), ['inbox', 'outbox']);
    for (const entry of query) {
      assert.equal(entry.body.ok, true);
      assert.ok(entry.body.result.entries.length >= 1);
      assert.equal(entry.body.result.entries[0].conversationId, 'conversation-1');
    }
    assert.equal(posts.filter((entry) => entry.method === 'message.history').length, 0);
    assert.equal(resolved.filter((entry) => entry.method === 'message.history').length, 0);
    await waitFor(
      () => posts.some(
        (entry) => entry.method === 'daemon.subscribe'
          && JSON.parse(entry.body || '{}').conversationId === 'c.defaultconversationaaaaaaa',
      ),
      'daemon.subscribe for selected direct conversation',
      10_000,
    );
    await delay(500);
    const quietFrom = Date.now();
    await delay(4_500);
    const quietHistoryReads = posts.filter(
      (entry) => entry.atMs >= quietFrom && entry.method === 'conversations.history',
    );
    assert.equal(quietHistoryReads.length, 0, 'silent chat must not poll conversations.history');
    assert.equal(posts.filter((entry) => entry.method === 'message.send').length, 1);

    const foregroundIdx = posts.length;
    await returnToForeground(page);
    await waitFor(
      () => posts.slice(foregroundIdx).some(
        (entry) => entry.method === 'daemon.subscribe'
          && JSON.parse(entry.body || '{}').conversationId === 'c.defaultconversationaaaaaaa',
      ),
      'foreground daemon.subscribe reconnect',
      10_000,
    );
    await waitFor(
      () => posts.slice(foregroundIdx).some(
        (entry) => entry.method === 'conversations.history'
          && JSON.parse(entry.body || '{}').conversationId === 'c.defaultconversationaaaaaaa',
      ),
      'foreground conversations.history reconcile',
      10_000,
    );
    assert.equal(posts.filter((entry) => entry.method === 'message.send').length, 1);

    const historyRequests = posts.filter((entry) => entry.method === 'conversations.history')
      .map((entry) => JSON.parse(entry.body));
    assert.ok(historyRequests.length >= 2, `expected initial + foreground history reads, got ${historyRequests.length}`);
    for (const params of historyRequests) assert.equal(params.conversationId, 'c.defaultconversationaaaaaaa');
    const history = (await Promise.all(receipts)).filter(Boolean)
      .filter((entry) => entry.method === 'conversations.history');
    assert.ok(history.length >= 1);
    for (const entry of history) assert.deepEqual(entry.body.result, history[0].body.result);
    assert.equal(history[0].body.result.conversationId, 'c.defaultconversationaaaaaaa');
    assert.equal(history[0].body.result.legacyConversationId, 'dc.example-default-conversation');
    assert.deepEqual(history[0].body.result.entries.map((row) => row.messageId), ['message-1']);

    const switchIdx = posts.length;
    await recentConversation(page, 'g.5nwm5tv7i6fkxiryphjufinzvu').click();
    const reply = chat.locator('[data-message-id="177b169b-10bc-5b64-b466-385489614053"]');
    await reply.getByText('please tag the release', { exact: true }).waitFor();
    await reply.getByText('@worker', { exact: true }).waitFor();
    await waitFor(
      () => posts.slice(switchIdx).some(
        (entry) => entry.method === 'daemon.subscribe'
          && JSON.parse(entry.body || '{}').conversationId === 'g.5nwm5tv7i6fkxiryphjufinzvu',
      ),
      'daemon.subscribe switches to group document',
      10_000,
    );
    assert.deepEqual(errors, []);
    return {
      focused, sendOutcome: sendAccepted ? 'accepted' : 'unknown', lookupOutcome,
      keysRetained: sendAccepted ? false : keyAfterSend === keyAfterLookup,
      sends: posts.filter((entry) => entry.method === 'message.send').length,
      lookups: posts.filter((entry) => entry.method === 'message.send.key_lookup').length,
      queryViews: query.map((entry) => entry.body.result.view).sort(),
      historyMessages: history[0].body.result.entries.length,
    };
  } finally {
    await browser.close();
  }
}

test('actual CLI Contract Mock chat workspace reads, sends and recovers without resending', { timeout: 300_000 }, async () => {
  if (!driverEnabled('contract-mock')) {
    recordNotRun('actual-cli chat-mock', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-chat-mock-', async (root) => {
    let gui = null;
    try {
      await prepareRoot(root);
      gui = await startActualGui({ root, driver: 'contract-mock', scenario: 'success', ttlMs: 180_000 });
      const result = await runChatMockBrowser(gui.handoffPath, gui.launchUrl, gui.origin);
      assert.equal(result.focused, '发消息');
      assert.equal(result.sendOutcome, 'accepted');
      assert.equal(result.lookupOutcome, 'not-needed');
      assert.equal(result.keysRetained, false);
      assert.equal(result.sends, 1);
      assert.equal(result.lookups, 0);
      assert.deepEqual(result.queryViews, ['inbox', 'outbox']);
      assert.equal(result.historyMessages, 1);
      await terminateGuiAndCheck(gui);
      process.stdout.write(
        `PASS actual-cli chat-mock outcome=${result.lookupOutcome} sends=${result.sends} ` +
        `lookups=${result.lookups} history=${result.historyMessages}\n`,
      );
    } finally {
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
    }
  });
});

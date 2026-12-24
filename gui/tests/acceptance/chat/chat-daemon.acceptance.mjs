/**
 * Decision record (S5 real-daemon 1:1 chat browser acceptance, 2026-11-22)
 * - Covers the 8 real-daemon 1:1 chat browser checks (REPORT items 2, 3, 4, 5,
 *   7, 10, 11, 13) using isolated `mobe daemon run` + `startActualGui` +
 *   Playwright Chromium without any `page.route`, `route.fulfill`, `route.abort`,
 *   or custom HTTP/net server code.
 * - Agents are created via real IPC `agent.create` and agent replies are written
 *   via real IPC `message.send` (`from = agent URI`, no model involvement) so
 *   isolated homes without provider credentials exercise the real daemon path.
 * - Test 1 verifies first send omits `conversationId`, adopts returned id,
 *   replaces local `"已发送"` row with recorded entry, stops `conversations.list`
 *   refreshes after attach, matches IPC `conversations.history` `messageId`,
 *   displays agent reply in the same conversation, reuses `adoptedId` on second
 *   send without duplicates, labels own row `'你'` and reply row with agent
 *   name, never calls `message.history`, subscribes to `documentId` via
 *   `daemon.subscribe`, emits zero history reads during silence, and reconciles
 *   on foreground return and tab switch.
 * - The two zero-read windows of Test 1 open on events (#1695). The first opens
 *   when the adopted conversation's own stream is posted, a history read after
 *   it is answered and no read is in flight: the reads caused by the send belong
 *   to the send. The second opens when a main-Agent poll has completed. That
 *   store re-reads `agent.list` ten seconds after its last read by design
 *   (`use-main-agent.ts`), so a 6-second window that starts there holds no poll
 *   and any `agent.list` in it is a read the open chat must not make.
 * - Test 2 uses `startIpcDropProxy` (`dropMethod: 'message.send'`) to drop one
 *   real `message.send` IPC response, verifies unknown-result recovery without
 *   auto-resend or auto-lookup while switching to `other`, verifies manual
 *   `查询原消息结果` settles onto `unique` while leaving `other` empty, and
 *   verifies legacy `conversationId` listing, reading, and reply preservation.
 * - Test 3 stops the daemon with `SIGTERM` (`stopChild`), verifies stream
 *   interruption preserves loaded messages, unlinks stale `daemon.sock`,
 *   restarts daemon on the same root (`prepareHome: false`), and verifies
 *   subscription reconnect and history reconciliation with 0 post-restart 5xx
 *   errors and no duplicate sends.
 */

import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { rm } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import {
  chatPage,
  evictGuiSession,
  isEventStreamResponse,
  launchBrowser,
  openChatPage,
  openFromPlus,
  openTargetChat,
  recentConversation,
  returnToForeground,
} from '../support/browser.mjs';
import {
  startActualGui,
  stopChild,
  terminateGuiAndCheck,
} from '../support/cli.mjs';
import {
  ipcCall,
  startRealDaemon,
} from '../support/daemon.mjs';
import {
  CONNECTED_READY,
  OWNER,
  pairedUserId,
  delay,
  driverEnabled,
  exists,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

const DAEMON_ENV = { MOBE_USER_ID: undefined };

function attachRecorder(page, origin) {
  const posts = [];
  const receipts = [];
  const pageErrors = [];
  const requestTimes = new WeakMap();
  const inFlight = new Map();
  page.on('pageerror', (error) => pageErrors.push(error.message));
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
    const atMs = Date.now();
    requestTimes.set(request, atMs);
    let params = null;
    try {
      params = JSON.parse(request.postData() ?? 'null');
    } catch {
      params = null;
    }
    posts.push({
      atMs,
      method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)),
      params,
    });
    if (posts.at(-1).method !== 'daemon.subscribe') inFlight.set(request, posts.at(-1).method);
  });
  for (const end of ['requestfinished', 'requestfailed']) page.on(end, (request) => inFlight.delete(request));
  page.on('response', async (response) => {
    const url = new URL(response.url());
    if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
    if (isEventStreamResponse(response)) return;
    const requestAtMs = requestTimes.get(response.request()) ?? Date.now();
    const body = await response.json().catch(() => null);
    receipts.push({
      requestAtMs, method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)),
      status: response.status(), body,
    });
  });
  return { posts, receipts, pageErrors, inFlight };
}

const READS = ['conversations.list', 'conversations.history', 'agent.list', 'agent.cell.get'];

function readsSettled(net) {
  return ![...net.inFlight.values()].some((method) => READS.includes(method));
}

async function waitForAttachedChat(net, documentId) {
  await waitFor(() => {
    const attached = net.posts.find((entry) => entry.method === 'daemon.subscribe'
      && entry.params?.conversationId === documentId);
    return attached !== undefined && readsSettled(net)
      && net.receipts.some((entry) => entry.method === 'conversations.history'
        && entry.requestAtMs >= attached.atMs && entry.body?.ok === true);
  }, 'the adopted conversation attached and its reads settled', 20_000);
}

async function waitForMainAgentPoll(net) {
  const from = Date.now();
  await waitFor(() => readsSettled(net) && net.receipts.some((entry) => entry.method === 'agent.list'
    && entry.requestAtMs >= from), 'a completed main Agent poll', 20_000);
}

async function openChatApp(page, handoffPath, launchUrl) {
  await page.goto(launchUrl, { waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  await waitFor(async () => !(await exists(handoffPath)), 'consumed handoff removal', 10_000);
  await openChatPage(page);
  await chatPage(page).waitFor();
}

async function createAgent(socketPath, name) {
  const created = await ipcCall(socketPath, 'agent.create', { name });
  assert.equal(created?.ok, true, `agent.create failed: ${JSON.stringify(created)}`);
  assert.equal(created?.created, true, `agent.create did not create ${name}`);
  return created;
}

async function agentUri(socketPath, name) {
  const targets = await ipcCall(socketPath, 'targets', { kind: 'agent' });
  const row = (targets.targets ?? []).find(
    (item) => item.displayName === name || item.targetUri?.endsWith(`:${name}`),
  );
  assert.ok(row?.targetUri, `agent uri not found for ${name}`);
  return row.targetUri;
}

async function sendAs(socketPath, from, to, message, conversationId) {
  return ipcCall(socketPath, 'message.send', {
    from,
    to: [to],
    message,
    summary: message.split('\n')[0].slice(0, 40),
    ...(conversationId === undefined ? {} : { conversationId }),
    idempotencyKey: `accept-s5-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`,
  });
}

async function documentIdOf(socketPath, agentAddress, conversationId) {
  const listed = await ipcCall(socketPath, 'conversations.list', { from: `user:u.${pairedUserId(OWNER)}` });
  const head = (listed.conversations ?? []).find(
    (entry) => entry.legacyConversationId === conversationId && entry.peer === agentAddress,
  );
  return head?.conversationId ?? null;
}

test('real-daemon new chat discovers a just-created Agent in the same page without a send', { timeout: 180_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli new chat after create', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('chat-create-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, { env: DAEMON_ENV });
      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      page.setDefaultTimeout(10_000);
      const net = attachRecorder(page, gui.origin);
      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await waitFor(async () => net.receipts.some(row => row.method === 'targets' && row.status === 200),
        'initial target read', 10_000);
      const document = await page.locator('body').elementHandle();
      for (const width of [390, 1440]) {
        const name = `newchat${width}`;
        await page.setViewportSize({ width, height: 900 });
        await openFromPlus(page, '创建 Agent', 'agent-create');
        await page.getByRole('textbox', { name: '名字', exact: true }).fill(name);
        const before = net.receipts.length;
        await page.getByRole('button', { name: '创建', exact: true }).click();
        await waitFor(async () => net.receipts.slice(before).some(row =>
          row.method === 'agent.create' && row.status === 200 && row.body?.result?.created === true),
        'successful agent creation', 10_000);
        const { agents } = await ipcCall(daemon.socketPath, 'agent.list', {});
        const agent = agents.find(row => row.actor === name);
        assert.ok(agent?.agentId);
        const { targets } = await ipcCall(daemon.socketPath, 'targets', { kind: 'agent' });
        const target = targets.find(row => row.agentId === agent.agentId);
        assert.equal(target?.deliverable, true);
        const uri = target.targetUri;
        if (width === 390) await page.getByRole('button', { name: '返回', exact: true }).click();
        const start = net.receipts.length;
        await openTargetChat(page, name);
        await chatPage(page).getByRole('heading', { name, exact: true }).waitFor();
        assert.ok(net.receipts.slice(start).some(row => row.method === 'targets' && row.status === 200 &&
          row.body?.result?.targets?.some(target => target.targetUri === uri && target.deliverable === true)));
        assert.equal(await document.evaluate(node => node.isConnected), true);
        assert.equal(net.posts.some(row => ['message.send', 'conversations.create'].includes(row.method)), false);
      }
      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

async function sendMessage(page, text) {
  await chatPage(page).getByRole('textbox', { name: '发消息', exact: true }).fill(text);
  await page.getByRole('button', { name: '发送' }).click();
}

test('real-daemon 1:1 chat happy path, reply, sender label, SSE silence/reconcile, and messageId parity', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli chat-daemon happy-path', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-chat-s5-t1-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, { env: { ...DAEMON_ENV, MOBE_SENDER_AUTH_MODE: 'observe' } });
      const unique = `s5-agent-${process.pid}-${Date.now()}`;
      await createAgent(daemon.socketPath, unique);
      const agent = await agentUri(daemon.socketPath, unique);
      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await openTargetChat(page, unique);
      await chatPage(page).and(page.locator('[data-chat-status="empty"]')).waitFor();

      const firstText = `s5-first-${Date.now()}`;
      await sendMessage(page, firstText);
      await waitFor(
        () => net.posts.some((entry) => entry.method === 'message.send'),
        'first message.send post',
        10_000,
      );
      const firstSendPost = net.posts.find((entry) => entry.method === 'message.send');
      assert.equal(Object.hasOwn(firstSendPost.params ?? {}, 'conversationId'), false);

      let sendAnswer = null;
      await waitFor(() => {
        const resolved = net.receipts;
        sendAnswer = resolved.find((entry) => entry.method === 'message.send' && entry.body?.ok === true);
        return sendAnswer !== undefined;
      }, 'first message.send response', 20_000);
      const adoptedId = sendAnswer.body.result.conversationId;
      const sentMessageId = sendAnswer.body.result.messageId;
      assert.equal(typeof adoptedId, 'string');
      assert.ok(adoptedId.length > 0);
      assert.equal(typeof sentMessageId, 'string');

      await page.locator(`li[data-message-id="${sentMessageId}"]`).waitFor({ timeout: 20_000 });
      assert.equal(await chatPage(page).locator('li[data-message-id]', { hasText: firstText }).count(), 1);
      assert.equal(await page.getByText('已发送').count(), 0);
      assert.equal(await page.getByText('历史尚未读取，这里只显示你刚发送的消息。').count(), 0);

      const documentId = await documentIdOf(daemon.socketPath, agent, adoptedId);
      assert.ok(documentId, 'documentId must be listed for adopted conversationId');
      await waitForAttachedChat(net, documentId);
      const quietFrom = Date.now();
      await delay(7_000);
      const quietListCalls = net.posts.filter(
        (entry) => entry.method === 'conversations.list' && entry.atMs >= quietFrom,
      );
      assert.equal(quietListCalls.length, 0);

      const historyPage = await ipcCall(daemon.socketPath, 'conversations.history', {
        from: `user:u.${pairedUserId(OWNER)}`,
        conversationId: documentId,
        mode: 'tail',
      });
      assert.equal(
        historyPage.entries.some((entry) => entry.messageId === sentMessageId),
        true,
      );

      const replyText = `s5-reply-${Date.now()}`;
      const { targets } = await ipcCall(daemon.socketPath, 'targets', { kind: 'user' });
      const inbox = targets.find(target => target.status === 'local-inbox');
      assert.ok(inbox?.targetUri, 'the isolated daemon advertises a canonical local inbox');
      assert.equal(inbox.targetUri, `user:u.${pairedUserId(OWNER)}`);
      const reply = await sendAs(daemon.socketPath, agent, inbox.targetUri, replyText, adoptedId);
      await page.locator('li[data-author="other"]', { hasText: replyText }).waitFor({ timeout: 15_000 });
      const resolvedAfterReply = net.receipts;
      const replyEntry = resolvedAfterReply
        .flatMap((entry) => (entry.method === 'conversations.history' ? (entry.body?.result?.entries ?? []) : []))
        .find((entry) => entry.messageId === reply.messageId);
      assert.equal(replyEntry?.conversationId, adoptedId);
      assert.equal(replyEntry?.from, agent);

      const secondText = `s5-second-${Date.now()}`;
      const sendCountBefore = net.posts.filter((entry) => entry.method === 'message.send').length;
      await sendMessage(page, secondText);
      await page.locator('li[data-author="me"]', { hasText: secondText }).first().waitFor({ timeout: 20_000 });
      const secondSendPost = net.posts.filter((entry) => entry.method === 'message.send')[sendCountBefore];
      assert.equal(secondSendPost?.params?.conversationId, adoptedId);

      const ownRow = chatPage(page).locator(`li[data-message-id="${sentMessageId}"]`);
      assert.equal(await ownRow.getAttribute('data-author'), 'me');
      const replyRow = chatPage(page).locator(`li[data-message-id="${reply.messageId}"]`);
      assert.equal(await replyRow.getAttribute('data-author'), 'other');
      assert.equal(await chatPage(page).getByRole('heading', { name: unique, exact: true }).count(), 1);

      await waitFor(
        () => net.posts.some((entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === documentId),
        'daemon.subscribe scoped to direct documentId',
        10_000,
      );
      await waitFor(
        () => net.receipts.some(
          (entry) => entry.method === 'conversations.history'
            && entry.body?.result?.entries?.some((row) => row.message === secondText),
        ),
        'second sent message settled in conversations.history',
        15_000,
      );
      await waitForMainAgentPoll(net);
      const silentFrom = Date.now();
      await delay(6_000);
      const silentPosts = net.posts.filter((entry) => entry.atMs >= silentFrom);
      assert.equal(net.posts.filter((entry) => entry.method === 'message.history').length, 0);
      const silentHistoryReads = silentPosts.filter((entry) => entry.method === 'conversations.history').length;
      const silentListReads = silentPosts.filter((entry) => entry.method === 'conversations.list').length;
      const silentAgentReads = silentPosts.filter((entry) => entry.method === 'agent.list').length;
      assert.equal(silentHistoryReads, 0, `expected 0 conversations.history reads while silent, got ${silentHistoryReads}`);
      assert.equal(silentListReads, 0, 'open silent chat does not re-read conversations.list');
      assert.equal(silentAgentReads, 0, 'open silent chat does not re-read agent.list');
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send').length, 2);

      const foregroundIdx = net.posts.length;
      await returnToForeground(page);
      await waitFor(
        () => net.posts.slice(foregroundIdx).some(
          (entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === documentId,
        ),
        'foreground daemon.subscribe reconnect for documentId',
        10_000,
      );
      await waitFor(
        () => net.posts.slice(foregroundIdx).some(
          (entry) => entry.method === 'conversations.history' && entry.params?.conversationId === documentId,
        ),
        'foreground conversations.history reconcile for documentId',
        10_000,
      );
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send').length, 2);

      await page.getByRole('button', { name: `与 ${unique} 新建对话`, exact: true }).click();
      await page.getByRole('tab', { name: /新对话/, selected: true }).waitFor();
      assert.equal(await ownRow.count(), 0);
      const separate = 'separate-' + Date.now();
      await sendMessage(page, separate);
      await waitFor(() => net.receipts.some(row =>
        row.method === 'message.send' && row.body?.ok && row.body.result.conversationId !== adoptedId
      ), 'new tab message.send accepted', 20_000);
      const third = net.posts.filter(row => row.method === 'message.send').at(-1);
      assert.ok(third.params.conversationId && third.params.conversationId !== adoptedId);
      const nextDocument = await documentIdOf(daemon.socketPath, agent, third.params.conversationId);
      assert.ok(nextDocument && nextDocument !== documentId);
      await waitFor(
        () => net.posts.some((entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === nextDocument),
        'daemon.subscribe switches to new direct tab documentId',
        10_000,
      );
      const strip = chatPage(page).getByRole('tablist');
      await strip.locator(`[data-tab-id="${nextDocument}"]`).waitFor();
      const backTabIdx = net.posts.length;
      await strip.locator(`[data-tab-id="${documentId}"]`).click();
      await ownRow.waitFor();
      await waitFor(
        () => net.posts.slice(backTabIdx).some(
          (entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === documentId,
        ),
        'daemon.subscribe returns to original direct documentId',
        10_000,
      );
      assert.equal(await chatPage(page).getByText(separate).count(), 0);
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send').length, 3);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(
        `PASS actual-cli chat-daemon-happy adopted=${adoptedId} silentHistoryReads=${silentHistoryReads} silentAgentReads=${silentAgentReads}\n`,
      );
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

test('real-daemon 1:1 chat recovers dropped message.send response and handles legacy conversationId', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli chat-daemon recovery-legacy', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-chat-s5-t2-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, {
        env: DAEMON_ENV,
        throughProxy: true,
        dropMethod: 'message.send',
      });
      const stamp = `${process.pid}-${Date.now()}`;
      const unique = `s5-unique-${stamp}`;
      const other = `s5-other-${stamp}`;
      await createAgent(daemon.upstreamPath, unique);
      await createAgent(daemon.upstreamPath, other);
      const uniqueUri = await agentUri(daemon.upstreamPath, unique);

      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);
      const activeHeading = async () => (await chatPage(page).getByRole('heading', { level: 1 }).innerText()).trim();

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await openTargetChat(page, other);
      await chatPage(page).and(page.locator('[data-chat-status="empty"]')).waitFor();
      await openTargetChat(page, unique);
      await chatPage(page).and(page.locator('[data-chat-status="empty"]')).waitFor();

      await sendMessage(page, `s5-drop-${Date.now()}`);
      await page.getByText('发送结果未知；不会自动重发，可用该操作键手动查询。').waitFor({ timeout: 20_000 });
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send').length, 1);
      assert.equal(daemon.proxy.dropped.length, 1);
      assert.equal(daemon.proxy.dropped[0].method, 'message.send');

      await openTargetChat(page, other);
      await chatPage(page).and(page.locator('[data-chat-status="empty"]')).waitFor();
      assert.equal(await activeHeading(), other);
      assert.equal(await page.getByRole('button', { name: '查询原消息结果' }).count(), 1);
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send.key_lookup').length, 0);

      await chatPage(page).getByRole('textbox', { name: '发消息', exact: true }).fill('an unsent draft');
      const send = chatPage(page).getByRole('button', { name: '发送', exact: true });
      assert.equal(await send.isDisabled(), true);
      await openTargetChat(page, unique);
      await chatPage(page).getByRole('button', { name: '查询原消息结果' }).click();
      let lookupReceipt = null;
      await waitFor(() => {
        const resolved = net.receipts;
        lookupReceipt = resolved.find(
          (entry) => entry.method === 'message.send.key_lookup' && entry.body?.result?.status === 'accepted',
        );
        return lookupReceipt !== undefined;
      }, 'accepted key_lookup response', 20_000);
      assert.equal(lookupReceipt.body.result.status, 'accepted');
      await page.locator('li[data-author="me"]').first().waitFor({ timeout: 20_000 });
      assert.equal(await activeHeading(), unique);

      await openTargetChat(page, other);
      await chatPage(page).and(page.locator('[data-chat-status="empty"]')).waitFor();
      assert.equal(await page.locator('li.chat-message').count(), 0);

      const legacyId = `legacy-conv-s5-${stamp}`;
      const legacyText1 = `s5-legacy-1-${Date.now()}`;
      const legacySend = await sendAs(daemon.upstreamPath, `user:u.${pairedUserId(OWNER)}`, uniqueUri, legacyText1, legacyId);
      assert.equal(legacySend.conversationId, legacyId);
      await waitFor(async () => {
        const listed = await ipcCall(daemon.upstreamPath, 'conversations.list', { from: `user:u.${pairedUserId(OWNER)}` });
        return (listed.conversations ?? []).some(
          (entry) => entry.legacyConversationId === legacyId && entry.peer === uniqueUri,
        );
      }, 'legacy conversation head in conversations.list', 20_000);

      const legacyDocument = await documentIdOf(daemon.upstreamPath, uniqueUri, legacyId);
      assert.ok(legacyDocument, 'a legacy conversation has a document id');
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await openChatPage(page);
      await recentConversation(page, legacyDocument).click();
      await chatPage(page).locator('li[data-author="me"]', { hasText: legacyText1 }).waitFor();

      const legacyText2 = `s5-legacy-2-${Date.now()}`;
      const sendsBeforeLegacy = net.posts.filter((entry) => entry.method === 'message.send').length;
      await sendMessage(page, legacyText2);
      await page.locator('li[data-author="me"]', { hasText: legacyText2 }).first().waitFor({ timeout: 20_000 });
      const legacySendPost = net.posts.filter((entry) => entry.method === 'message.send')[sendsBeforeLegacy];
      await waitFor(() => net.receipts.some(entry => entry.method === 'message.send'
        && entry.body?.result?.conversationId === legacyId), 'accepted legacy-thread send', 20_000);
      assert.equal(legacySendPost?.params?.conversationId, legacyId);

      const unsettledKey = randomBytes(32).toString('base64url');
      const sendsBeforeAbandon = net.posts.filter((entry) => entry.method === 'message.send').length;
      const lookupsBeforeReload = net.receipts.filter((entry) => entry.method === 'message.send.key_lookup').length;
      await page.evaluate(key => sessionStorage.setItem('mobe.gui.chat.send.operationKey', key), unsettledKey);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await openChatPage(page);
      await recentConversation(page, legacyDocument).click();
      await waitFor(() => net.receipts.filter((entry) => entry.method === 'message.send.key_lookup')
        .slice(lookupsBeforeReload).some(entry => entry.body?.result?.status === 'unknown'), 'unknown key lookup after reload', 20_000);
      const composer = chatPage(page).getByRole('textbox', { name: '发消息', exact: true });
      await composer.waitFor();
      const abandon = chatPage(page).getByRole('button', { name: '放弃该操作键', exact: true });
      await abandon.press('Enter');
      await abandon.waitFor({ state: 'detached' });
      assert.equal(await composer.evaluate(element => document.activeElement === element), true);
      assert.equal(await page.evaluate(() => sessionStorage.getItem('mobe.gui.chat.send.operationKey')), null);
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send').length, sendsBeforeAbandon);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli chat-daemon-recovery-legacy legacyId=${legacyId}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null && daemon.proxy !== null) await daemon.proxy.close().catch(() => undefined);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

test('real-daemon 1:1 chat survives daemon SIGTERM stop and recovers cleanly after restart', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli chat-daemon restart-recovery', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-chat-s5-t3-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, { env: DAEMON_ENV });
      const unique = `s5-restart-${process.pid}-${Date.now()}`;
      await createAgent(daemon.socketPath, unique);
      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await openTargetChat(page, unique);
      await chatPage(page).and(page.locator('[data-chat-status="empty"]')).waitFor();

      const firstText = `s5-before-stop-${Date.now()}`;
      await sendMessage(page, firstText);
      await page.locator('li[data-author="me"]', { hasText: firstText })
        .waitFor({ timeout: 20_000 });
      await waitFor(async () => net.receipts.some(entry => entry.method === 'conversations.history'
        && entry.body?.result?.entries?.some(row => row.message === firstText)), 'recorded message before daemon stop', 20_000);
      assert.equal(await page.getByText('已发送').count(), 0);

      await stopChild(daemon.child);
      await waitFor(
        async () => (await page.getByText('消息更新失败', { exact: false }).count()) > 0
          || (await page.getByText('历史消息读取失败', { exact: false }).count()) > 0
          || (await page.getByText('更新中断', { exact: false }).count()) > 0,
        'interruption or failure notice after daemon stop',
        30_000,
      );
      assert.ok(
        (await page.locator('li.chat-message').count()) >= 1,
        'already-loaded messages must remain visible while daemon is stopped',
      );

      await rm(join(root, 'state', 'daemon.sock'), { force: true });
      daemon = await startRealDaemon(root, { env: DAEMON_ENV, prepareHome: false });
      const restartAt = Date.now();
      await delay(2_000);

      const retry = chatPage(page).getByRole('button', { name: '重试', exact: true });
      if (await retry.isVisible()) await retry.click();
      await waitFor(
        async () => (await page.getByText('消息更新失败', { exact: false }).count()) === 0
          && (await page.getByText('历史消息读取失败', { exact: false }).count()) === 0
          && (await page.getByText('更新中断', { exact: false }).count()) === 0
          && (await chatPage(page).getByText(firstText, { exact: true }).count()) === 1
          && net.posts.some((entry) => entry.atMs >= restartAt && entry.method === 'daemon.subscribe')
          && net.receipts.some((entry) => entry.requestAtMs >= restartAt
            && entry.method === 'conversations.history' && entry.body?.ok === true),
        'recorded messages, subscription reconnect, and history reconciliation recover after daemon restart',
        20_000,
      );
      assert.equal(net.posts.filter((entry) => entry.method === 'message.send').length, 1);

      await delay(500);
      const settled = net.receipts;
      const afterRestart = settled.filter((entry) => entry.requestAtMs >= restartAt);
      assert.ok(afterRestart.length >= 1, 'expected settled responses after restart');
      const serverErrors = afterRestart.filter((entry) => entry.status >= 500);
      assert.equal(serverErrors.length, 0, `expected 0 post-restart 5xx responses, got ${JSON.stringify(serverErrors)}`);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli chat-daemon-restart-recovery postRestart=${afterRestart.length}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});


test('an evicted chat keeps an unsent draft and never resends a refused write', { timeout: 120_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('evicted chat draft', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('evict-', async (root) => {
    let daemon, gui, browser;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, { env: DAEMON_ENV });
      await createAgent(daemon.upstreamPath, 'eviction-chat');
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage();
      const net = attachRecorder(page, gui.origin);
      const sessions = [];
      page.on('response', async response => {
        if (new URL(response.url()).pathname === '/daemon/session' && response.ok()) {
          sessions.push(await response.json());
        }
      });
      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await openTargetChat(page, 'eviction-chat');
      const input = chatPage(page).getByRole('textbox', { name: '发消息', exact: true });
      const draft = 'unsent while this tab is evicted';
      await input.fill(draft);
      const [opener] = sessions;
      assert.ok(opener);
      await evictGuiSession(page, gui.origin, opener);
      const refused = page.waitForResponse(response => new URL(response.url()).pathname === '/daemon/request/message.send');
      await chatPage(page).getByRole('button', { name: '发送', exact: true }).evaluate(button => button.click());
      assert.equal((await refused).status(), 401);
      assert.equal(sessions.length, 1);
      await returnToForeground(page);
      await waitFor(() => sessions.length === 2, 'one foreground refresh of the evicted tab', 10_000);
      await input.waitFor();
      assert.equal(await input.inputValue(), draft);
      assert.equal(net.posts.filter(entry => entry.method === 'message.send').length, 1);
      assert.deepEqual(net.pageErrors, []);
      await terminateGuiAndCheck(gui, { daemon });
    } finally {
      await browser?.close();
      if (gui && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon && daemon.child.exitCode === null) await stopChild(daemon.child);
    }
  });
});

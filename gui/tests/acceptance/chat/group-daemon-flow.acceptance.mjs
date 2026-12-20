/**
 * Decision record (S6, GUI rework P1, and #1286): Real daemon group acceptance covers the recent conversation list,
 * SSE subscription scope isolation, zero history reads during silence, foreground reconciliation, membership events,
 * send receipts without duplicate sends, quotes, and departed member names.
 * Isolated agents send through IPC, and the group is created through the CLI.
 * Keyboard coverage follows the creation page, including the New menu, member switch and Back control.
 * At 390px the sidebar serves as home and opens a conversation through either a recent row or Contacts.
 */

import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import test from 'node:test';
import { promisify } from 'node:util';
import {
  chatPage,
  isEventStreamResponse,
  launchBrowser,
  openChatPage,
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
  MOBE,
  OWNER,
  cleanEnvironment,
  delay,
  driverEnabled,
  exists,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

const runCli = promisify(execFile);

function nextKey(tag) {
  return `accept-s6-${tag}-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function attachRecorder(page, origin) {
  const posts = [];
  const receipts = [];
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(error.message));
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
    let params = null;
    try {
      params = JSON.parse(request.postData() ?? 'null');
    } catch {
      params = null;
    }
    posts.push({
      atMs: Date.now(),
      method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)),
      params,
    });
  });
  page.on('response', (response) => {
    const url = new URL(response.url());
    if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
    if (isEventStreamResponse(response)) return;
    const postCountAtResponse = posts.length;
    receipts.push(
      response.json().then((body) => ({
        postCountAtResponse,
        atMs: Date.now(),
        method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)),
        status: response.status(),
        body,
      })).catch(() => null),
    );
  });
  return { posts, receipts, pageErrors };
}

async function settledReceipts(net, fromIndex = 0) {
  return (await Promise.all(net.receipts.slice(fromIndex))).filter(Boolean);
}

async function waitForReceipt(net, fromIndex, method, predicate, label, timeoutMs = 20_000) {
  let found = null;
  await waitFor(async () => {
    const resolved = await settledReceipts(net, fromIndex);
    found = resolved.find((entry) => entry.method === method && predicate(entry)) ?? null;
    return found !== null;
  }, label, timeoutMs);
  return found;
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
  return name;
}

async function agentRow(socketPath, name) {
  const targets = await ipcCall(socketPath, 'targets', { kind: 'agent' });
  const row = (targets.targets ?? []).find(
    (item) => item.displayName === name || item.targetUri?.endsWith(`:${name}`),
  );
  assert.ok(row?.targetUri && row?.agentId, `agent target not found for ${name}`);
  return { uri: row.targetUri, agentId: row.agentId, name };
}

async function sendFromComposer(page, text) {
  await chatPage(page).getByRole('textbox', { name: '发消息', exact: true }).fill(text);
  await page.getByRole('button', { name: '发送', exact: true }).click();
}

const groupRow = recentConversation;
const messageRow = (page, messageId) => chatPage(page).locator(`li[data-message-id="${messageId}"]`);

async function historyLoaded(page) {
  await chatPage(page).locator('ol[aria-label="消息"]').waitFor();
}

async function clickGroupAndVerifySingleRead(page, net, groupId, title) {
  const openIdx = net.posts.length;
  const openReceiptIdx = net.receipts.length;
  await groupRow(page, groupId).click();
  await chatPage(page).getByRole('heading', { name: title, exact: true }).waitFor();
  const initial = await waitForReceipt(net, openReceiptIdx, 'conversations.history',
    entry => entry.body?.ok && entry.body.result.conversationId === groupId, 'initial group conversations.history response', 10_000);
  const postsUntilReceipt = net.posts.slice(openIdx, initial.postCountAtResponse)
    .filter(entry => entry.method === 'conversations.history' && entry.params?.conversationId === groupId);
  assert.equal(postsUntilReceipt.length, 1, `expected single conversations.history until receipt, got ${postsUntilReceipt.length}`);
  const firstOpen = postsUntilReceipt[0];
  assert.equal(firstOpen.params?.conversationId, groupId);
  assert.equal(firstOpen.params?.mode, 'tail');
  assert.equal(firstOpen.params?.cursor, undefined);
  await historyLoaded(page);
  const openHistories = net.posts.slice(openIdx).filter((entry) => entry.method === 'conversations.history');
  assert.ok(openHistories.every(entry => entry.params?.conversationId === groupId));
  const modes = initial.body.result.headCursor ? ['tail', 'after', 'tail'] : ['tail', 'tail'];
  assert.deepEqual(openHistories.map(entry => entry.params.mode), modes.slice(0, openHistories.length));
  if (openHistories[1]?.params.mode === 'after') {
    assert.equal(openHistories[1].params.cursor, initial.body.result.headCursor);
  }
  return firstOpen;
}

test('real-daemon group list, SSE isolation/reconcile, messages, reply, and departed member names', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli group-daemon-flow', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-group-s6-flow-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, { env: { MOBE_SENDER_AUTH_MODE: 'observe' } });
      const stamp = `${process.pid}-${Date.now()}`;
      const nameA = await createAgent(daemon.socketPath, `s6-ga-${stamp}`);
      const nameB = await createAgent(daemon.socketPath, `s6-gb-${stamp}`);
      const rowA = await agentRow(daemon.socketPath, nameA);
      const rowB = await agentRow(daemon.socketPath, nameB);
      const cliEnv = {
        ...cleanEnvironment(root),
        MOBE_DAEMON_AUTOSTART: '0',
        MOBE_SERVICE_AUTOINSTALL: '0',
      };
      const { stdout: groupStdout } = await runCli(
        MOBE,
        ['message', 'group', 'create', '--title', '发布组', '--member', rowA.agentId, '--member', nameB, '--json'],
        { env: cliEnv, cwd: root, timeout: 60_000, maxBuffer: 1024 * 1024 },
      );
      const createdGroup = JSON.parse(groupStdout.trim());
      const groupId = createdGroup.conversationId;
      assert.equal(typeof groupId, 'string');
      assert.ok(groupId.length > 0);

      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await groupRow(page, groupId).waitFor();

      assert.ok((await groupRow(page, groupId).innerText()).includes('发布组'));

      await clickGroupAndVerifySingleRead(page, net, groupId, '发布组');

      const membershipSpans = chatPage(page).locator('.chat-stream__event[data-message-id]');
      await waitFor(async () => (await membershipSpans.count()) === 3, '3 initial membership rows', 10_000);
      const initialMembershipTexts = (await membershipSpans.allInnerTexts()).map((text) => text.trim());
      assert.deepEqual(initialMembershipTexts, [
        '你创建了群聊「发布组」',
        `你添加了 ${nameA}`,
        `你添加了 ${nameB}`,
      ]);
      await waitFor(
        () => net.posts.some((entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === groupId),
        'daemon.subscribe scoped to groupId',
        10_000,
      );
      await delay(500);
      const steadyStart = Date.now();
      await delay(6_000);
      const steadyPosts = net.posts.filter((entry) => entry.atMs >= steadyStart);
      const steadyHistories = steadyPosts.filter((entry) => entry.method === 'conversations.history');
      assert.equal(steadyHistories.length, 0, `expected 0 conversations.history reads during silence, got ${steadyHistories.length}`);
      assert.equal(steadyPosts.filter((entry) => entry.method === 'conversations.list').length, 0);
      assert.equal(
        steadyPosts.filter((entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId !== groupId).length,
        0,
      );

      const fgIdx = net.posts.length;
      await returnToForeground(page);
      await waitFor(
        () => net.posts.slice(fgIdx).some((entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === groupId),
        'foreground daemon.subscribe reconnect for groupId',
        10_000,
      );
      await waitFor(
        () => net.posts.slice(fgIdx).some((entry) => entry.method === 'conversations.history' && entry.params?.conversationId === groupId),
        'foreground conversations.history reconcile for groupId',
        10_000,
      );

      const firstText = `s6-a-first-${stamp}`;
      const firstBeforeMs = Date.now();
      const firstAnswer = await ipcCall(daemon.socketPath, 'message.send', {
        from: rowA.uri,
        conversationId: groupId,
        message: firstText,
        summary: firstText.slice(0, 40),
        idempotencyKey: nextKey('g2-a'),
      });
      const firstRow = page.locator('li[data-author="other"]', { hasText: firstText });
      await firstRow.waitFor({ timeout: 10_000 });
      const firstLatencyMs = Date.now() - firstBeforeMs;
      assert.ok(firstLatencyMs <= 5_000, `expected first agent message within 5000ms, got ${firstLatencyMs}ms`);
      assert.equal((await firstRow.locator('.chat-message__author').innerText()).trim(), nameA);

      const ownerText = `s6-owner-${stamp}`;
      const ownerPostIdx = net.posts.length;
      const ownerReceiptIdx = net.receipts.length;
      await sendFromComposer(page, ownerText);
      const ownerReceipt = await waitForReceipt(
        net,
        ownerReceiptIdx,
        'conversations.post',
        (entry) => entry.body?.ok === true,
        'owner conversations.post receipt',
      );
      assert.equal(net.posts.slice(ownerPostIdx).filter((entry) => entry.method === 'conversations.post').length, 1);
      const ownerMessageId = ownerReceipt.body.result.messageId;
      assert.equal(typeof ownerMessageId, 'string');
      const ownerRow = messageRow(page, ownerMessageId);
      await ownerRow.waitFor();
      assert.equal(await ownerRow.getAttribute('data-author'), 'me');
      assert.equal(await ownerRow.getByText(ownerText, { exact: true }).count(), 1);
      assert.equal(await ownerRow.locator('.chat-message__delivery').count(), 0);
      const ownerHistory = await ipcCall(daemon.socketPath, 'conversations.history', {
        from: `user:${OWNER}`, conversationId: groupId, mode: 'tail',
      });
      assert.equal(ownerHistory.entries.filter(entry => entry.messageId === ownerMessageId).length, 1);

      const replyFromAText = `s6-a-reply-${stamp}`;
      const replyBeforeMs = Date.now();
      const replyAnswer = await ipcCall(daemon.socketPath, 'message.send', {
        from: rowA.uri,
        conversationId: groupId,
        message: replyFromAText,
        summary: replyFromAText.slice(0, 40),
        replyTo: ownerMessageId,
        idempotencyKey: nextKey('g2-reply'),
      });
      await page.locator('li[data-author="other"]', { hasText: replyFromAText }).waitFor({ timeout: 10_000 });
      const replyLatencyMs = Date.now() - replyBeforeMs;
      assert.ok(replyLatencyMs <= 5_000, `expected agent reply within 5000ms, got ${replyLatencyMs}ms`);
      const agentQuote = messageRow(page, replyAnswer.messageId).getByRole('button', { name: '查看原消息：你' });
      assert.equal(await agentQuote.getAttribute('data-quote-id'), ownerMessageId);
      assert.equal(await agentQuote.getByText(ownerText, { exact: true }).count(), 1);

      const g4Text = `s6-g4-${stamp}`;
      const g4PostIdx = net.posts.length;
      const g4ReceiptIdx = net.receipts.length;
      await sendFromComposer(page, g4Text);
      const g4Receipt = await waitForReceipt(
        net,
        g4ReceiptIdx,
        'conversations.post',
        (entry) => entry.body?.ok === true,
        'G4 conversations.post receipt',
      );
      const g4Posts = net.posts.slice(g4PostIdx).filter((entry) => entry.method === 'conversations.post');
      assert.equal(g4Posts.length, 1);
      assert.equal(g4Receipt.body.result.operationId, g4Posts[0].params.idempotencyKey);
      const g4MessageId = g4Receipt.body.result.messageId;
      await messageRow(page, g4MessageId).waitFor();
      assert.equal(await chatPage(page).getByText(g4Text, { exact: true }).count(), 1);
      assert.equal(await messageRow(page, g4MessageId).locator('.chat-message__delivery').count(), 0);
      const g4History = await ipcCall(daemon.socketPath, 'conversations.history', {
        from: `user:${OWNER}`,
        conversationId: groupId,
        mode: 'tail',
      });
      assert.equal(g4History.entries.some((entry) => entry.messageId === g4MessageId), true);

      await messageRow(page, firstAnswer.messageId).getByRole('button', { name: /^回复：/ }).click();
      const composerQuote = chatPage(page).getByRole('group', { name: `回复 ${nameA}`, exact: true });
      assert.equal(await composerQuote.getByText(firstText, { exact: true }).count(), 1);
      const g5Text = `s6-g5-reply-${stamp}`;
      const g5PostIdx = net.posts.length;
      const g5ReceiptIdx = net.receipts.length;
      await sendFromComposer(page, g5Text);
      await page.locator('li[data-author="me"]', { hasText: g5Text }).first().waitFor({ timeout: 15_000 });
      const g5Receipt = await waitForReceipt(
        net,
        g5ReceiptIdx,
        'conversations.post',
        (entry) => entry.body?.ok === true,
        'G5 conversations.post receipt',
      );
      const g5Posts = net.posts.slice(g5PostIdx).filter((entry) => entry.method === 'conversations.post');
      assert.equal(g5Posts.length, 1);
      assert.equal(g5Posts[0].params.replyTo, firstAnswer.messageId);
      const g5MessageId = g5Receipt.body.result.messageId;
      const replyQuote = messageRow(page, g5MessageId).getByRole('button', { name: `查看原消息：${nameA}` });
      await replyQuote.waitFor();
      assert.equal(await replyQuote.getAttribute('data-quote-id'), firstAnswer.messageId);
      assert.equal(await replyQuote.getByText(firstText, { exact: true }).count(), 1);
      const g5History = await ipcCall(daemon.socketPath, 'conversations.history', {
        from: `user:${OWNER}`,
        conversationId: groupId,
        mode: 'tail',
      });
      const g5Entry = g5History.entries.find((entry) => entry.messageId === g5MessageId);
      assert.equal(g5Entry?.replyTo?.messageId, firstAnswer.messageId);

      const events = chatPage(page).locator('.chat-stream__event[data-message-id]');
      const messages = chatPage(page).locator('li[data-author][data-message-id]');
      assert.equal(await events.count(), 3);
      assert.equal(await events.getByRole('button', { name: /^回复：/ }).count(), 0);
      assert.equal(await messages.getByRole('button', { name: /^回复：/ }).count(), await messages.count());

      await openTargetChat(page, nameB);
      const oneToOneText = `s6-1to1-${stamp}`;
      const oneToOneReceiptIdx = net.receipts.length;
      await sendFromComposer(page, oneToOneText);
      await page.locator('li[data-author="me"]', { hasText: oneToOneText }).first().waitFor({ timeout: 15_000 });
      await waitForReceipt(
        net,
        oneToOneReceiptIdx,
        'message.send',
        (entry) => entry.body?.ok === true,
        '1:1 message.send receipt',
      );
      await delay(3_500);

      const isoSwitchIdx = net.posts.length;
      await clickGroupAndVerifySingleRead(page, net, groupId, '发布组');
      await waitFor(
        () => net.posts.slice(isoSwitchIdx).some(
          (entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId === groupId,
        ),
        'daemon.subscribe returns to groupId',
        10_000,
      );
      await delay(500);
      const isoStart = Date.now();
      await delay(5_000);
      const isoPosts = net.posts.filter((entry) => entry.atMs >= isoStart);
      const isoHistories = isoPosts.filter((entry) => entry.method === 'conversations.history');
      assert.equal(isoHistories.length, 0, `expected 0 group history reads during silence, got ${isoHistories.length}`);
      assert.equal(
        isoPosts.filter((entry) => entry.method === 'daemon.subscribe' && entry.params?.conversationId !== groupId).length,
        0,
      );
      assert.equal(isoPosts.filter((entry) => entry.method === 'conversations.list').length, 0);
      assert.equal(isoPosts.filter((entry) => entry.method === 'conversations.post' || entry.method === 'message.send').length, 0);

      const backToBIdx = net.posts.length;
      await openTargetChat(page, nameB);
      await waitFor(
        () => net.posts.slice(backToBIdx).some(
          (entry) => entry.method === 'conversations.history' && entry.params?.conversationId !== groupId,
        ),
        '1:1 conversations.history reconciles on switch',
        8_000,
      );
      await waitFor(
        () => net.posts.slice(backToBIdx).some(
          (entry) => entry.method === 'daemon.subscribe'
            && typeof entry.params?.conversationId === 'string'
            && entry.params.conversationId !== groupId,
        ),
        '1:1 daemon.subscribe switches to direct documentId',
        8_000,
      );

      await groupRow(page, groupId).click();
      await historyLoaded(page);
      await ipcCall(daemon.socketPath, 'conversations.members.remove', {
        from: `user:${OWNER}`,
        conversationId: groupId,
        memberId: rowA.agentId,
        idempotencyKey: nextKey('g10-remove'),
      });
      await page.getByText(`你移除了 ${nameA}`, { exact: false }).waitFor({ timeout: 10_000 });
      assert.equal(
        (await messageRow(page, firstAnswer.messageId).locator('.chat-message__author').innerText()).trim(),
        nameA,
      );

      const preview = await ipcCall(daemon.socketPath, 'agent.destroy.preview', { name: nameA });
      const destroyed = await ipcCall(daemon.socketPath, 'agent.destroy', { operationId: preview.operationId });
      assert.equal(destroyed?.destroyed, true);

      const input = chatPage(page).getByRole('textbox', { name: '发消息', exact: true });
      const unsent = '群聊未发送草稿\n刷新后继续编辑';
      const beforeReload = net.posts.length;
      await input.fill(unsent);
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await openChatPage(page);
      await chatPage(page).waitFor();
      await groupRow(page, groupId).click();
      await historyLoaded(page);
      assert.equal(await input.inputValue(), unsent);
      assert.equal(net.posts.slice(beforeReload).some(entry =>
        entry.method === 'conversations.post' || entry.method === 'message.send'), false);
      await input.fill('');

      assert.equal(
        (await messageRow(page, firstAnswer.messageId).locator('.chat-message__author').innerText()).trim(),
        nameA,
      );
      const allAuthors = await page.locator('li.chat-message .chat-message__author').allInnerTexts();
      assert.equal(allAuthors.filter((text) => /^a\./.test(text.trim())).length, 0);
      const ipcHistoryAfter = await ipcCall(daemon.socketPath, 'conversations.history', {
        from: `user:${OWNER}`,
        conversationId: groupId,
        mode: 'tail',
      });
      assert.equal(ipcHistoryAfter.memberNames?.[rowA.agentId], nameA);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli group-daemon-flow groupId=${groupId}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

async function openNarrowGroupFixture(root) {
  await prepareRoot(root);
  const daemon = await startRealDaemon(root);
  const stamp = `${process.pid}-${Date.now()}`;
  const nameA = await createAgent(daemon.socketPath, `s6-na-${stamp}`);
  const nameB = await createAgent(daemon.socketPath, `s6-nb-${stamp}`);
  const rowA = await agentRow(daemon.socketPath, nameA);
  const rowB = await agentRow(daemon.socketPath, nameB);
  const created = await ipcCall(daemon.socketPath, 'conversations.create', {
    from: `user:${OWNER}`,
    title: 'G11 窄屏群',
    members: [rowA.agentId, rowB.agentId],
    idempotencyKey: nextKey('g11-create'),
  });
  return { daemon, groupId: created.conversationId, title: 'G11 窄屏群', agentName: nameA };
}

async function phoneFrame(page) {
  return page.evaluate(() => {
    const frame = document.querySelector('.app-frame');
    const main = document.querySelector('.app-main');
    const box = main.getBoundingClientRect();
    return {
      home: frame.classList.contains('app-frame--home'),
      shellPage: frame.getAttribute('data-shell-page'),
      mainVisible: box.width > 0 && getComputedStyle(main).display !== 'none',
    };
  });
}

async function waitForPhoneScreen(page, home, label) {
  await waitFor(async () => (await phoneFrame(page)).home === home, label, 10_000);
}

async function backToPhoneHome(page) {
  await chatPage(page).getByRole('button', { name: '返回', exact: true }).click();
  await waitForPhoneScreen(page, true, 'the phone home screen after 返回');
  assert.equal(await chatPage(page).getAttribute('data-chat-kind'), 'none', '返回 closes the open conversation');
}

async function assertCreatePageKeyboard(page, firstMember) {
  const sidebar = page.getByRole('navigation', { name: '侧栏', exact: true });
  const createButton = sidebar.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: '新建', exact: true });
  await createButton.focus();
  await page.keyboard.press('Enter');
  const menu = page.getByRole('menu', { name: '新建', exact: true });
  const entry = menu.getByRole('menuitem', { name: '新建群聊', exact: true });
  await entry.focus();
  await page.keyboard.press('Enter');
  const form = page.locator('[data-page="group-new"]');
  await form.getByRole('heading', { name: '新建群聊', exact: true }).waitFor();
  const title = form.getByRole('textbox', { name: '群聊名称', exact: true });
  await title.focus();
  await page.keyboard.type('键盘创建');
  assert.equal(await title.inputValue(), '键盘创建');
  const member = form.getByRole('switch', { name: `${firstMember} · Agent`, exact: true });
  await member.focus();
  await page.keyboard.press('Space');
  assert.equal(await member.getAttribute('aria-checked'), 'true');
  assert.equal(await form.getByRole('button', { name: '创建群聊', exact: true }).isEnabled(), true);
  const back = form.getByRole('button', { name: '返回对话', exact: true });
  await back.focus();
  await page.keyboard.press('Enter');
  await form.waitFor({ state: 'hidden' });
  await openChatPage(page);
}

test('real-daemon create-group page is operable by keyboard', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli group-daemon-create-keyboard', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-group-s6-dialog-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      const fixture = await openNarrowGroupFixture(root);
      daemon = fixture.daemon;
      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await groupRow(page, fixture.groupId).waitFor();
      await assertCreatePageKeyboard(page, fixture.agentName);

      const overflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      assert.ok(
        overflow.scrollWidth <= overflow.innerWidth,
        `expected no horizontal overflow, got scrollWidth=${overflow.scrollWidth} innerWidth=${overflow.innerWidth}`,
      );
      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli group-daemon-create-keyboard groupId=${fixture.groupId}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

test('real-daemon phone home at 390px: the sidebar is the home screen, a recent row and 发消息 in contacts open a conversation and 返回 goes home', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli group-daemon-narrow-home', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-group-s6-home-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      const fixture = await openNarrowGroupFixture(root);
      daemon = fixture.daemon;
      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await waitFor(async () => !(await exists(gui.handoffPath)), 'consumed handoff removal', 10_000);
      await openChatPage(page);
      const home = await page.evaluate(() => {
        const frame = document.querySelector('.app-frame');
        const sidebar = document.querySelector('.app-sidebar');
        const main = document.querySelector('.app-main');
        const rect = (node) => {
          const box = node.getBoundingClientRect();
          return { x: box.x, width: box.width, visible: box.width > 0 && getComputedStyle(node).display !== 'none' };
        };
        return {
          home: frame.classList.contains('app-frame--home'),
          shellPage: frame.getAttribute('data-shell-page'),
          sidebar: rect(sidebar),
          main: rect(main),
          chatLayoutCount: document.querySelectorAll('section[data-page="chat"]').length,
          scrollWidth: document.documentElement.scrollWidth,
          innerWidth: window.innerWidth,
        };
      });
      assert.equal(home.shellPage, 'chat');
      assert.equal(home.home, true, 'the chat route without a conversation is the home screen on a phone');
      assert.equal(home.sidebar.visible, true);
      assert.equal(home.main.visible, false, 'the main area is hidden on the home screen');
      assert.equal(home.chatLayoutCount, 1, 'the shared chat page stays mounted');
      assert.ok(Math.abs(home.sidebar.width - 390) <= 1, `the sidebar fills the width: ${JSON.stringify(home.sidebar)}`);
      assert.ok(home.scrollWidth <= home.innerWidth, `expected no horizontal overflow, got ${JSON.stringify(home)}`);

      await page.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: '新建', exact: true }).click();
      const menu = page.getByRole('menu', { name: '新建' });
      await menu.waitFor();
      const entries = await menu.getByRole('menuitem').evaluateAll((nodes) => nodes.map((node) => node.textContent?.trim() ?? ''));
      assert.deepEqual(entries, ['创建 Agent', '新建群聊']);
      const menuBox = await menu.boundingBox();
      assert.ok(menuBox && menuBox.x >= 0 && menuBox.x + menuBox.width <= 390, `the ＋ menu fits the width: ${JSON.stringify(menuBox)}`);
      await page.keyboard.press('Escape');
      await menu.waitFor({ state: 'hidden' });
      assert.equal(await page.locator('.app-frame').getAttribute('data-shell-page'), 'chat');

      const recents = page.getByRole('navigation', { name: '最近对话' });
      const groupItem = recents.locator(`li[data-conversation-id="${fixture.groupId}"]`);
      await groupItem.waitFor();
      assert.ok((await groupItem.innerText()).includes(fixture.title), 'the recent list names the group');
      const historyFrom = net.posts.length;
      await groupItem.getByRole('button').click();
      await waitForPhoneScreen(page, false, 'a conversation screen after opening a recent row');
      const opened = await phoneFrame(page);
      assert.deepEqual(opened, { home: false, shellPage: 'chat', mainVisible: true }, 'a recent row opens its conversation');
      await chatPage(page).getByRole('heading', { name: fixture.title, exact: true }).waitFor();
      await waitFor(async () => net.posts.slice(historyFrom).some((entry) => entry.method === 'conversations.history'
        && entry.params?.conversationId === fixture.groupId), 'the group history read on open', 10_000);
      await backToPhoneHome(page);

      await openTargetChat(page, fixture.agentName);
      await waitForPhoneScreen(page, false, 'a conversation screen after 发消息');
      assert.deepEqual(await phoneFrame(page), { home: false, shellPage: 'chat', mainVisible: true },
        '发消息 in contacts opens the conversation on a phone');
      await chatPage(page).getByRole('heading', { name: fixture.agentName, exact: true }).waitFor();
      await backToPhoneHome(page);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli group-daemon-narrow-home groupId=${fixture.groupId} home=${JSON.stringify(home)}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

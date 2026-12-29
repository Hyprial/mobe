/**
 * Decision record (S6 and GUI rework P1): Real daemon group writes are exercised through the creation page,
 * group conversation and object panel. IPC lets the suite verify persisted members, a real rejected member,
 * and the single recorded outcome when a post or create response is lost.
 * The sidebar guide and group panel share the member read. Count requests for the existing
 * group from launch, including a read completed before the panel opens.
 * Group member removal is a daemon capability. The P1 group panel exposes adding members.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import {
  chatPage,
  isEventStreamResponse,
  launchBrowser,
  openChatPage,
  openFromPlus,
  openTargetChat,
  recentConversation,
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
  delay,
  driverEnabled,
  exists,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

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
    receipts.push(
      response.json().then((body) => ({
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
async function openGroupCreation(page) {
  await openFromPlus(page, '新建群聊', 'group-new');
  const form = page.locator('[data-page="group-new"]');
  await form.getByRole('textbox', { name: '群聊名称', exact: true }).waitFor();
  return form;
}

async function historyLoaded(page) {
  await chatPage(page).locator('ol[aria-label="消息"]').waitFor();
}

test('real-daemon group chat recovers dropped conversations.post answer without auto-resend', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli group-daemon-post-drop', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-group-s6-g6-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, {
        throughProxy: true,
        dropMethod: 'conversations.post',
      });
      const stamp = `${process.pid}-${Date.now()}`;
      const nameA = await createAgent(daemon.upstreamPath, `s6-g6a-${stamp}`);
      const nameB = await createAgent(daemon.upstreamPath, `s6-g6b-${stamp}`);
      const rowA = await agentRow(daemon.upstreamPath, nameA);
      const rowB = await agentRow(daemon.upstreamPath, nameB);
      const created = await ipcCall(daemon.upstreamPath, 'conversations.create', {
        from: `user:${OWNER}`,
        title: 'G6 群',
        members: [rowA.agentId, rowB.agentId],
        idempotencyKey: nextKey('g6-create'),
      });
      const groupId = created.conversationId;

      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await openTargetChat(page, nameB);
      await groupRow(page, groupId).waitFor();
      await groupRow(page, groupId).click();
      await historyLoaded(page);

      const lostText = `s6-g6-lost-${stamp}`;
      const postIdx = net.posts.length;
      await sendFromComposer(page, lostText);
      const unknownNotice = page.getByText('发送结果未知；请在上方消息里确认是否已发出。');
      await unknownNotice.waitFor({ timeout: 20_000 });

      assert.equal(await chatPage(page).getByRole('textbox', { name: '发消息', exact: true }).inputValue(), lostText);
      assert.equal(await page.getByRole('button', { name: '发送', exact: true }).isDisabled(), true);
      assert.equal(await chatPage(page).getByRole('button', { name: /重试|重发/ }).count(), 0);

      await delay(4_000);
      assert.equal(net.posts.slice(postIdx).filter((entry) => entry.method === 'conversations.post').length, 1);

      assert.equal(daemon.proxy.dropped.length, 1);
      assert.equal(daemon.proxy.dropped[0].method, 'conversations.post');
      assert.equal(daemon.proxy.dropped[0].response?.result?.ok, true);

      await waitFor(
        async () => (await page.locator('li.chat-message', { hasText: lostText }).count()) >= 1,
        'G6 subscription brings persisted message into history',
        12_000,
      );
      assert.equal(await page.locator('li.chat-message', { hasText: lostText }).count(), 1);
      const ipcHistory = await ipcCall(daemon.upstreamPath, 'conversations.history', {
        from: `user:${OWNER}`,
        conversationId: groupId,
        mode: 'tail',
      });
      assert.equal(ipcHistory.entries.filter((entry) => entry.message === lostText).length, 1);

      await openTargetChat(page, nameB);
      const oneToOneText = `s6-g6-1to1-${stamp}`;
      const oneToOnePostIdx = net.posts.length;
      const oneToOneReceiptIdx = net.receipts.length;
      await sendFromComposer(page, oneToOneText);
      await page.locator('li[data-author="me"]', { hasText: oneToOneText }).first().waitFor({ timeout: 15_000 });
      await waitForReceipt(
        net,
        oneToOneReceiptIdx,
        'message.send',
        (entry) => entry.body?.ok === true,
        'G6 1:1 message.send receipt',
      );
      assert.equal(net.posts.slice(oneToOnePostIdx).filter((entry) => entry.method === 'message.send').length, 1);

      await groupRow(page, groupId).click();
      await historyLoaded(page);
      await unknownNotice.waitFor({ timeout: 10_000 });
      await page.getByRole('button', { name: '关闭提示' }).click();
      assert.equal(await unknownNotice.count(), 0);
      assert.equal(await page.getByRole('button', { name: '发送', exact: true }).isEnabled(), true);

      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.locator(CONNECTED_READY).waitFor();
      await openChatPage(page);
      await chatPage(page).waitFor();
      await groupRow(page, groupId).waitFor();
      await groupRow(page, groupId).click();
      await historyLoaded(page);
      assert.equal(await page.locator('li.chat-message', { hasText: lostText }).count(), 1);
      assert.equal(await unknownNotice.count(), 0);
      assert.equal(await chatPage(page).getByRole('textbox', { name: '发消息', exact: true }).inputValue(), '');
      assert.equal(await chatPage(page).getByRole('textbox', { name: '发消息', exact: true }).isEnabled(), true);
      assert.equal(await chatPage(page).getByRole('button', { name: '发送', exact: true }).count(), 0);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli group-daemon-post-drop groupId=${groupId}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null && daemon.proxy !== null) await daemon.proxy.close().catch(() => undefined);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

test('real-daemon UI group creation, member addition and real AGENT_NOT_FOUND rejection', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli group-daemon-create-members', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-group-s6-admin-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root);
      const stamp = `${process.pid}-${Date.now()}`;
      const names = {};
      const rows = {};
      for (const label of ['a', 'b', 'c', 'd']) {
        names[label] = await createAgent(daemon.socketPath, `s6-gm-${label}-${stamp}`);
        rows[label] = await agentRow(daemon.socketPath, names[label]);
      }
      const existingGroup = await ipcCall(daemon.socketPath, 'conversations.create', {
        from: `user:${OWNER}`,
        title: 'G8 群',
        members: [rows.a.agentId, rows.b.agentId],
        idempotencyKey: nextKey('g8-create'),
      });
      const existingGroupId = existingGroup.conversationId;

      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      await groupRow(page, existingGroupId).waitFor();
      const openIdx = net.posts.length;
      const form = await openGroupCreation(page);
      const candidates = form.getByRole('group', { name: '选择群成员', exact: true });
      await candidates.getByRole('searchbox', { name: '成员', exact: true }).waitFor();
      for (const name of Object.values(names)) {
        await candidates.getByRole('switch', { name: `${name} · Agent`, exact: true }).waitFor();
      }
      assert.equal(await candidates.getByRole('switch').count(), Object.keys(names).length);
      assert.equal(net.posts.slice(openIdx).filter(entry => entry.method === 'conversations.create').length, 0);

      const newTitle = `G7 新群 ${stamp}`;
      await page.getByLabel('群聊名称').fill(newTitle);
      await form.getByRole('switch', { name: `${names.c} · Agent`, exact: true }).click();
      const submitIdx = net.posts.length;
      const submitReceiptIdx = net.receipts.length;
      await form.getByRole('button', { name: '创建群聊', exact: true }).click();
      await form.waitFor({ state: 'hidden' });
      const createReceipt = await waitForReceipt(
        net,
        submitReceiptIdx,
        'conversations.create',
        (entry) => entry.body?.ok === true,
        'G7 conversations.create receipt',
      );
      const newGroupId = createReceipt.body.result.conversationId;
      await chatPage(page).getByRole('heading', { name: newTitle, exact: true }).waitFor();
      await groupRow(page, newGroupId).waitFor();
      await historyLoaded(page);
      const createPosts = net.posts.slice(submitIdx).filter(entry => entry.method === 'conversations.create');
      assert.equal(createPosts.length, 1);
      assert.deepEqual(createPosts[0].params.members, [rows.c.agentId]);
      assert.ok(net.posts.slice(submitIdx).some(entry => entry.method === 'conversations.history'
        && entry.params.conversationId === newGroupId));

      const g7MsgText = `s6-g7-first-${stamp}`;
      const g7ReceiptIdx = net.receipts.length;
      await sendFromComposer(page, g7MsgText);
      await page.locator('li[data-author="me"]', { hasText: g7MsgText }).first().waitFor({ timeout: 15_000 });
      const g7PostReceipt = await waitForReceipt(
        net,
        g7ReceiptIdx,
        'conversations.post',
        (entry) => entry.body?.ok === true,
        'G7 first conversations.post receipt',
      );
      assert.equal(g7PostReceipt.body.result.ok, true);
      const newGroupDetail = await ipcCall(daemon.socketPath, 'conversations.get', {
        from: `user:${OWNER}`,
        conversationId: newGroupId,
      });
      assert.deepEqual(
        newGroupDetail.members.map((member) => member.memberId).sort(),
        [rows.c.agentId, `user:${OWNER}`].sort(),
      );

      await groupRow(page, existingGroupId).click();
      await historyLoaded(page);
      const members = page.getByRole('list', { name: '群聊成员', exact: true });
      const groupParams = { from: `user:${OWNER}`, conversationId: existingGroupId };
      const checkPanel = async (hasB) => {
        const expected = [groupParams.from, rows.a.agentId, ...(hasB ? [rows.b.agentId] : [])];
        const detail = await ipcCall(daemon.socketPath, 'conversations.get', groupParams);
        assert.deepEqual(detail.members.map(member => member.memberId).sort(), expected.sort());
        const start = net.posts.length;
        await chatPage(page).getByRole('button', { name: '打开对象面板', exact: true }).click();
        await members.getByText(names.a, { exact: true }).waitFor();
        assert.equal(net.posts.slice(start).filter(entry => entry.method === 'conversations.get'
          && entry.params?.conversationId === existingGroupId).length, 1);
        assert.equal(await members.getByRole('listitem').count(), expected.length);
        assert.equal(await members.getByText(names.b, { exact: true }).count(), Number(hasB));
        assert.equal(await members.getByRole('button', { name: /移除/ }).count(), 0);
      };
      await checkPanel(true);
      for (const action of ['remove', 'add']) {
        await page.getByRole('button', { name: '关闭面板', exact: true }).click();
        await members.waitFor({ state: 'hidden' });
        await ipcCall(daemon.socketPath, `conversations.members.${action}`, {
          ...groupParams,
          ...(action === 'add' ? { member: rows.b.agentId } : { memberId: rows.b.agentId }),
          idempotencyKey: nextKey(`panel-${action}`),
        });
        await checkPanel(action === 'add');
      }

      await page.getByRole('button', { name: '管理成员', exact: true }).click();
      await page.getByRole('button', { name: /添加成员/ }).click();
      const candidateList = page.getByRole('list', { name: '待添加成员', exact: true });
      await candidateList.getByRole('checkbox', { name: names.c, exact: true }).click();
      const membershipPosts = start => net.posts.slice(start).filter(entry =>
        ['conversations.get', 'conversations.members.add', 'conversations.members.remove'].includes(entry.method));
      const addIdx = net.posts.length;
      await page.getByRole('button', { name: '下一步', exact: true }).click();
      await page.getByRole('button', { name: '确认添加', exact: true }).waitFor();
      assert.deepEqual(membershipPosts(addIdx), []);
      await page.getByRole('button', { name: '确认添加', exact: true }).click();
      await members.getByText(names.c, { exact: true }).waitFor();
      const addPosts = membershipPosts(addIdx);
      assert.deepEqual(addPosts.map(entry => [entry.method, entry.params.conversationId]), [
        ['conversations.get', existingGroupId],
        ['conversations.members.add', existingGroupId],
      ]);
      assert.equal(addPosts[1].params.member, rows.c.agentId);
      assert.equal(await members.getByRole('listitem').count(), 4);
      const detailAfterAdd = await ipcCall(daemon.socketPath, 'conversations.get', {
        from: `user:${OWNER}`, conversationId: existingGroupId,
      });
      assert.deepEqual(detailAfterAdd.members.map(member => member.memberId).sort(),
        [rows.a.agentId, rows.b.agentId, rows.c.agentId, `user:${OWNER}`].sort());

      await page.getByRole('button', { name: /添加成员/ }).click();
      await candidateList.getByRole('checkbox', { name: names.d, exact: true }).click();
      const preview = await ipcCall(daemon.socketPath, 'agent.destroy.preview', { name: names.d });
      const destroyed = await ipcCall(daemon.socketPath, 'agent.destroy', { operationId: preview.operationId });
      assert.equal(destroyed?.destroyed, true);
      const rejectReceiptIdx = net.receipts.length;
      await page.getByRole('button', { name: '下一步', exact: true }).click();
      await page.getByRole('button', { name: '确认添加', exact: true }).click();
      const rejectReceipt = await waitForReceipt(net, rejectReceiptIdx, 'conversations.members.add',
        () => true, 'AGENT_NOT_FOUND rejection receipt');
      assert.equal(rejectReceipt.body?.error?.code ?? rejectReceipt.body?.code, 'AGENT_NOT_FOUND');
      await candidateList.getByRole('status').getByText(/找不到这个 Agent/).waitFor();
      await candidateList.getByRole('button', { name: '放弃', exact: true }).click();
      assert.equal(await candidateList.getByText(/找不到这个 Agent/).count(), 0);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli group-daemon-create-members newGroupId=${newGroupId}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

test('real-daemon group create recovers dropped conversations.create answer with identical idempotencyKey', { timeout: 300_000 }, async () => {
  if (!driverEnabled('daemon')) {
    recordNotRun('actual-cli group-daemon-create-drop', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-group-s6-g9-', async (root) => {
    let daemon = null;
    let gui = null;
    let browser = null;
    try {
      await prepareRoot(root);
      daemon = await startRealDaemon(root, {
        throughProxy: true,
        dropMethod: 'conversations.create',
      });
      const stamp = `${process.pid}-${Date.now()}`;
      const nameA = await createAgent(daemon.upstreamPath, `s6-g9a-${stamp}`);

      gui = await startActualGui({ root, driver: 'daemon', ttlMs: 300_000 });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
      page.setDefaultTimeout(20_000);
      const net = attachRecorder(page, gui.origin);

      await openChatApp(page, gui.handoffPath, gui.launchUrl);
      const form = await openGroupCreation(page);

      const title = `G9 群 ${stamp}`;
      await page.getByLabel('群聊名称').fill(title);
      await form.getByRole('switch', { name: `${nameA} · Agent`, exact: true }).click();

      const firstIdx = net.posts.length;
      await form.getByRole('button', { name: '创建群聊', exact: true }).click();
      const unknownNotice = form.locator('.ui-notice--warning').filter({ hasText: '建群结果未知' });
      await unknownNotice.waitFor({ timeout: 15_000 });
      const retryButton = unknownNotice.getByRole('button', { name: '重试建群', exact: true });
      assert.equal(await retryButton.count(), 1);
      const firstCreates = net.posts.slice(firstIdx).filter((entry) => entry.method === 'conversations.create');
      assert.equal(firstCreates.length, 1);

      const retryIdx = net.posts.length;
      const retryReceiptIdx = net.receipts.length;
      await unknownNotice.getByRole('button', { name: '核实结果', exact: true }).click();
      await waitForReceipt(net, retryReceiptIdx, 'conversations.list', entry => entry.body?.ok === true, 'read group directory');
      await retryButton.click();
      const dialog = page.getByRole('dialog', { name: '重试建群？' });
      await dialog.getByText('如果上次请求没有送达，这次将创建群聊。').waitFor();
      assert.ok((await dialog.innerText()).includes(title));
      assert.ok((await dialog.innerText()).includes(nameA));
      await dialog.getByRole('button', { name: '取消', exact: true }).click();
      await dialog.waitFor({ state: 'hidden' });
      await retryButton.click();
      const confirm = dialog.getByRole('button', { name: '确认重试', exact: true });
      await confirm.waitFor();
      assert.ok(!net.posts.slice(retryIdx).some(entry =>
        ['conversations.create', 'conversations.members.add'].includes(entry.method)));
      await confirm.click();
      await form.waitFor({ state: 'hidden' });
      await chatPage(page).getByRole('heading', { name: title, exact: true }).waitFor();
      const retryCreates = net.posts.slice(retryIdx).filter((entry) => entry.method === 'conversations.create');
      assert.equal(retryCreates.length, 1);
      assert.deepEqual(retryCreates[0].params, firstCreates[0].params);

      const retryReceipt = await waitForReceipt(
        net,
        retryReceiptIdx,
        'conversations.create',
        (entry) => entry.body?.ok === true,
        'G9 retry conversations.create receipt',
      );
      assert.equal(daemon.proxy.dropped.length, 1);
      assert.equal(daemon.proxy.dropped[0].method, 'conversations.create');
      assert.equal(
        daemon.proxy.dropped[0].response?.result?.conversationId,
        retryReceipt.body.result.conversationId,
      );

      const groupsList = await ipcCall(daemon.upstreamPath, 'conversations.list', {
        from: `user:${OWNER}`,
        kinds: ['group'],
      });
      const matches = (groupsList.conversations ?? []).filter((entry) => entry.kind === 'group' && entry.title === title);
      assert.equal(matches.length, 1);

      assert.deepEqual(net.pageErrors, []);
      await browser.close();
      browser = null;
      await terminateGuiAndCheck(gui, { daemon });
      process.stdout.write(`PASS actual-cli group-daemon-create-drop groupId=${retryReceipt.body.result.conversationId}\n`);
    } finally {
      if (browser !== null) await browser.close().catch(() => undefined);
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
      if (daemon !== null && daemon.proxy !== null) await daemon.proxy.close().catch(() => undefined);
      if (daemon !== null) await stopChild(daemon.child);
    }
  });
});

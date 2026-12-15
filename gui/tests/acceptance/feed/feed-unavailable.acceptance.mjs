/**
 * Decision record (conversation recap blocks #746, 2026-12-13):
 * - Adapted from the earlier all-unavailable feed/notifications acceptance test once the real daemon wired
 *   `feed.blocks.*`, `conversations.block.edit`, and `conversations.members.publish.set` and retired the
 *   14 legacy `feed.*` and `conversations.recap(s).*` operations.
 * - Verifies that the 14 retired names are absent from `daemon.catalog`, OpenAPI, and `/daemon/session`, and
 *   that `notifications.*` (bell) remain the 3 `DECLARED_ONLY` / `unsupported` operations refused over IPC
 *   and never dispatched by the browser.
 * - Verifies that the 12 live block/feed methods are served and exercises the live group human recap creation,
 *   in-place author edit, publish whitelist switch, publish to feed, live feed view interactions (like, save,
 *   tag filter, reply, `mobe://feed/...` ref resolution), and unpublish against a throwaway daemon and browser.
 */

import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { chatPage, launchBrowser, recentConversation } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, OWNER, REPO_ROOT, driverEnabled, recordNotRun, waitFor, withRoot } from '../support/home.mjs';

const LIVE_METHODS = [
  'conversations.block.edit', 'conversations.members.publish.set',
  'feed.blocks.get', 'feed.blocks.like.set', 'feed.blocks.list', 'feed.blocks.publish',
  'feed.blocks.read', 'feed.blocks.ref.resolve', 'feed.blocks.related.list',
  'feed.blocks.replies.list', 'feed.blocks.save.set', 'feed.blocks.status',
];
const RETIRED_METHODS = [
  'conversations.recap.request', 'conversations.recap.status', 'conversations.recap.tags.add',
  'conversations.recaps.list',
  'feed.get', 'feed.like.set', 'feed.list', 'feed.publish', 'feed.read',
  'feed.ref.resolve', 'feed.related.list', 'feed.replies.list', 'feed.save.set', 'feed.status',
];
const NOTIFICATION_METHODS = ['notifications.list', 'notifications.seen', 'notifications.status'];
const FORBIDDEN_CALLS = [...RETIRED_METHODS, ...NOTIFICATION_METHODS];
const TRACKED_FAMILY = /^(feed\.|notifications\.|conversations\.recaps?\.)/;

const GROUP_TITLE = '联调验收群';
const AGENT_NAME = 'gui14-live-agent';
const INITIAL_RECAP = '上线前已完成动态块联调验收';
const EDITED_RECAP = '上线前已完成动态块端到端验收';
const REPLY_TEXT = '已复核通过';

const feedPage = page => page.locator('[data-page="feed"]');
const sidebar = page => page.locator('.app-sidebar');

function checkCatalog(catalog) {
  const byName = new Map(catalog.methods.map(row => [row.name, row]));
  for (const name of LIVE_METHODS) {
    const row = byName.get(name);
    assert.ok(row, `missing live method in catalog: ${name}`);
    assert.equal(row.callable, true, `${name} should be callable`);
    assert.notEqual(row.state, 'unsupported', `${name} should not be unsupported`);
    assert.notEqual(row.reason, 'DECLARED_ONLY', `${name} should not be DECLARED_ONLY`);
  }
  for (const name of RETIRED_METHODS) {
    assert.equal(byName.has(name), false, `retired method still present in catalog: ${name}`);
  }
  const unavailableRows = catalog.methods.filter(({ name }) => TRACKED_FAMILY.test(name) && !LIVE_METHODS.includes(name));
  assert.deepEqual(unavailableRows.map(({ name }) => name).sort(), NOTIFICATION_METHODS);
  for (const row of unavailableRows) {
    assert.equal(row.state, 'unsupported', row.name);
    assert.equal(row.callable, false, row.name);
    assert.equal(row.reason, 'DECLARED_ONLY', row.name);
  }
  return unavailableRows;
}

async function toSidebar(page) {
  for (let i = 0; i < 3; i += 1) {
    if (await sidebar(page).isVisible()) return;
    const back = page.locator('.app-main .ui-shell-back:visible').first();
    await waitFor(
      async () => (await sidebar(page).isVisible()) || (await back.count()) > 0,
      'sidebar or visible back button',
      10_000,
    );
    if (await sidebar(page).isVisible()) return;
    await back.click();
    await waitFor(
      async () => (await sidebar(page).isVisible()) || (await back.count()) === 0,
      'return to sidebar',
      10_000,
    );
  }
  await sidebar(page).waitFor();
}

async function checkBellAndEmptyFeed(page, width, height) {
  await page.setViewportSize({ width, height });
  await toSidebar(page);
  await sidebar(page).getByRole('button', { name: '新建', exact: true }).waitFor();
  await sidebar(page).getByRole('button', { name: '通知', exact: true }).click();
  await page.getByRole('button', { name: '查看通知' }).click();
  await page.getByText('通知暂不可用。', { exact: true }).first().waitFor();
  await page.keyboard.press('Escape');
  await sidebar(page).getByRole('button', { name: /^动态(?:，|$)/ }).click();
  await feedPage(page).waitFor();
  await feedPage(page).getByText('还没有动态。', { exact: true }).waitFor();
  assert.equal(await page.getByText('动态暂不可用。', { exact: true }).count(), 0);
  if (width <= 820) {
    await toSidebar(page);
  }
}

async function seedLiveGroup(socketPath) {
  const created = await ipcCall(socketPath, 'agent.create', { name: AGENT_NAME });
  assert.equal(created.created, true);
  const group = await ipcCall(socketPath, 'conversations.create', {
    from: `user:${OWNER}`,
    title: GROUP_TITLE,
    members: [created.agent.agentId],
    idempotencyKey: `gui14-live-group-${Date.now()}`,
  });
  assert.ok(group.conversationId);
  return { socketPath, groupId: group.conversationId, agentId: created.agent.agentId, agentName: AGENT_NAME };
}

async function runLiveGroupRecapAndFeedFlow(page, origin, fixture) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await toSidebar(page);
  const row = recentConversation(page, fixture.groupId);
  await row.waitFor();
  await row.click();
  const chat = chatPage(page);
  await chat.getByRole('heading', { name: GROUP_TITLE, exact: true }).waitFor();
  await chat.locator('ol[aria-label="消息"]').waitFor();

  const recapToggle = chat.getByRole('button', { name: '发小结', exact: true });
  await recapToggle.click();
  assert.equal(await recapToggle.getAttribute('aria-pressed'), 'true');
  await chat.getByRole('textbox', { name: '小结标签', exact: true }).fill('release, live');
  await chat.getByRole('textbox', { name: '发消息', exact: true }).fill(INITIAL_RECAP);
  const [postResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/conversations.post`),
    chat.getByRole('button', { name: '发送', exact: true }).click(),
  ]);
  const postPayload = await postResp.json();
  assert.equal(postPayload.ok, true, JSON.stringify(postPayload));
  const blockId = postPayload.result.messageId;
  assert.ok(blockId, 'conversations.post must return messageId');

  const recapCard = chat.locator(`li[data-message-id="${blockId}"]`).getByRole('article', { name: 'Recap', exact: true });
  await recapCard.waitFor();
  await recapCard.getByText(INITIAL_RECAP).waitFor();
  await recapCard.getByText('#release', { exact: true }).waitFor();
  await recapCard.getByText('#live', { exact: true }).waitFor();

  await recapCard.getByRole('button', { name: '编辑', exact: true }).click();
  await recapCard.getByRole('textbox', { name: '小结正文', exact: true }).fill(EDITED_RECAP);
  await recapCard.getByRole('textbox', { name: '标签', exact: true }).fill('release, verified');
  const [editResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/conversations.block.edit`),
    recapCard.getByRole('button', { name: '保存', exact: true }).click(),
  ]);
  const editPayload = await editResp.json();
  assert.equal(editPayload.ok, true, JSON.stringify(editPayload));
  await recapCard.getByText(EDITED_RECAP).waitFor();
  await recapCard.getByText('#verified', { exact: true }).waitFor();
  await recapCard.locator('.chat-recap__edited').waitFor();

  const publishBtn = recapCard.getByRole('button', { name: '发布到动态', exact: true });
  await publishBtn.waitFor();
  const [pubResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/feed.blocks.publish`),
    publishBtn.click(),
  ]);
  const pubPayload = await pubResp.json();
  assert.equal(pubPayload.ok, true, JSON.stringify(pubPayload));
  assert.equal(pubPayload.result.published, true);
  await recapCard.getByText('已发布到动态', { exact: true }).waitFor();

  await chat.getByRole('button', { name: '打开对象面板', exact: true }).click();
  const panel = page.getByRole('complementary', { name: GROUP_TITLE, exact: true });
  await panel.getByRole('list', { name: '群聊成员' }).waitFor();
  const agentSwitch = panel.getByRole('switch', { name: `允许 ${fixture.agentName} 发布动态`, exact: true });
  await agentSwitch.waitFor();
  assert.equal(await agentSwitch.getAttribute('aria-checked'), 'false');
  const [wlResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/conversations.members.publish.set`),
    agentSwitch.click(),
  ]);
  const wlPayload = await wlResp.json();
  assert.equal(wlPayload.ok, true, JSON.stringify(wlPayload));
  assert.equal(wlPayload.result.canPublish, true);
  await waitFor(async () => (await agentSwitch.getAttribute('aria-checked')) === 'true', 'publish whitelist enabled', 10_000);
  await panel.getByRole('button', { name: '关闭面板', exact: true }).click();
  await panel.waitFor({ state: 'detached' });

  const ref = `mobe://feed/${fixture.groupId}/${blockId}`;
  await chat.getByRole('textbox', { name: '发消息', exact: true }).fill(`查看 ${ref}`);
  const [refMsgResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/conversations.post`),
    chat.getByRole('button', { name: '发送', exact: true }).click(),
  ]);
  assert.equal((await refMsgResp.json()).ok, true);
  const blockKey = `${fixture.groupId}/${blockId}`;
  const refButton = chat.getByRole('button', { name: ref, exact: true }).first();
  await refButton.waitFor();
  const [chatRefResolve] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/feed.blocks.ref.resolve`),
    refButton.click(),
  ]);
  assert.equal((await chatRefResolve.json()).ok, true);
  await feedPage(page).locator(`[data-block-key="${blockKey}"].feed-card--target`).waitFor();
  const card = feedPage(page).locator(`[data-block-key="${blockKey}"]`);
  await card.waitFor();
  await card.getByText(EDITED_RECAP).waitFor();
  await card.getByText(GROUP_TITLE, { exact: true }).waitFor();

  const [likeResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/feed.blocks.like.set`),
    card.getByRole('button', { name: /^喜欢/ }).click(),
  ]);
  const likePayload = await likeResp.json();
  assert.equal(likePayload.ok, true, JSON.stringify(likePayload));
  assert.equal(likePayload.result.liked, true);
  assert.equal(likePayload.result.likeCount, 1);

  const [saveResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/feed.blocks.save.set`),
    card.getByRole('button', { name: /^收藏/ }).click(),
  ]);
  const savePayload = await saveResp.json();
  assert.equal(savePayload.ok, true, JSON.stringify(savePayload));
  assert.equal(savePayload.result.saved, true);

  await card.getByRole('button', { name: '只看 #verified 的动态', exact: true }).click();
  const clearFilter = page.locator('.app-main > .ui-shell-page').getByRole('button', { name: '退出筛选', exact: true });
  await clearFilter.waitFor();
  await card.waitFor();
  await clearFilter.click();
  await clearFilter.waitFor({ state: 'hidden' });

  await card.getByRole('button', { name: /^评论/ }).click();
  const replyComposer = card.getByLabel('续写这段对话', { exact: true });
  await replyComposer.waitFor();
  await replyComposer.fill(REPLY_TEXT);
  const [replyResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/conversations.post`),
    card.getByRole('button', { name: '续写', exact: true }).click(),
  ]);
  const replyPayload = await replyResp.json();
  assert.equal(replyPayload.ok, true);
  await card.getByText(REPLY_TEXT).waitFor();
  const history = await ipcCall(fixture.socketPath, 'conversations.history', {
    from: `user:${OWNER}`, conversationId: fixture.groupId, mode: 'tail',
  });
  const source = history.entries.find(entry => entry.messageId === blockId);
  const reply = history.entries.find(entry => entry.messageId === replyPayload.result.messageId);
  assert.equal(source?.message, EDITED_RECAP);
  assert.equal(reply?.message, REPLY_TEXT);
  assert.deepEqual(reply.replyTo, { messageId: blockId, from: source.from, excerpt: EDITED_RECAP });

  await sidebar(page).getByRole('button', { name: '搜索', exact: true }).click();
  const search = page.getByRole('searchbox', { name: '搜索对话', exact: true });
  await search.focus();
  const [resolveResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/feed.blocks.ref.resolve`),
    search.evaluate((input, value) => {
      const clipboardData = new DataTransfer();
      clipboardData.setData('text/plain', value);
      input.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
    }, ref),
  ]);
  const resolvePayload = await resolveResp.json();
  assert.equal(resolvePayload.ok, true, JSON.stringify(resolvePayload));
  assert.equal(resolvePayload.result.conversationId, fixture.groupId);
  assert.equal(resolvePayload.result.blockId, blockId);
  await feedPage(page).locator(`[data-block-key="${blockKey}"].feed-card--target`).waitFor();

  const [unpubResp] = await Promise.all([
    page.waitForResponse(r => r.url() === `${origin}/daemon/request/feed.blocks.publish`),
    card.getByRole('button', { name: '下架', exact: true }).click(),
  ]);
  const unpubPayload = await unpubResp.json();
  assert.equal(unpubPayload.ok, true, JSON.stringify(unpubPayload));
  assert.equal(unpubPayload.result.published, false);
  await feedPage(page).getByText('还没有动态。', { exact: true }).waitFor();
  await toSidebar(page);
  await row.click();
  const quote = chat.locator(`li[data-message-id="${reply.messageId}"] .chat-message__quote-text`);
  await quote.waitFor();
  assert.equal(await quote.textContent(), EDITED_RECAP);
  return { blockId };
}

test('real daemon serves live feed.blocks.* with 14 retired names absent and bell unavailable', { timeout: 240_000 }, async t => {
  if (!driverEnabled('daemon')) {
    recordNotRun('live feed.blocks and unavailable notifications', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('gui14-', async root => {
    const daemon = await startRealDaemon(root, { env: { MOBE_USER_ID: undefined } });
    let gui;
    let browser;
    try {
      const catalog = await ipcCall(daemon.socketPath, 'daemon.catalog', {});
      const document = JSON.parse(await readFile(join(REPO_ROOT, 'contract/daemon-request/openapi.json'), 'utf8'));
      for (const name of RETIRED_METHODS) {
        assert.equal(Object.hasOwn(document.paths, '/daemon/request/' + name), false, `retired method in OpenAPI: ${name}`);
      }
      const notificationRows = checkCatalog(catalog);
      assert.equal(notificationRows.length, 3);
      for (const row of notificationRows) {
        const operation = document.paths['/daemon/request/' + row.name].post;
        const example = operation['x-mobe-examples'].find(item => item.kind === 'success');
        await assert.rejects(ipcCall(daemon.socketPath, row.name, example.params), error => {
          const refusal = JSON.parse(error.message);
          assert.equal(refusal.code, 'METHOD_NOT_FOUND', row.name);
          assert.deepEqual(refusal.data, { method: row.name, reason: 'DECLARED_ONLY' });
          return true;
        });
      }
      const fixture = await seedLiveGroup(daemon.socketPath);
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      page.setDefaultTimeout(20_000);
      const calls = [];
      const errors = [];
      page.on('pageerror', err => errors.push(err.message));
      page.on('request', request => {
        const url = new URL(request.url());
        if (url.origin === gui.origin && url.pathname.startsWith('/daemon/request/')) {
          calls.push(decodeURIComponent(url.pathname.slice('/daemon/request/'.length)));
        }
      });
      const [session] = await Promise.all([
        page.waitForResponse(r => r.url() === gui.origin + '/daemon/session' && r.ok()),
        page.goto(gui.launchUrl),
      ]);
      await page.locator(CONNECTED_READY).waitFor();
      const payload = await session.json();
      assert.equal(payload.driver, 'daemon');
      const sessionNames = new Set(payload.catalog.methods.map(row => row.name));
      const served = new Set(payload.catalog.methods.filter(row => row.callable).map(row => row.name));
      for (const name of LIVE_METHODS) {
        assert.ok(served.has(name), `session catalog missing callable ${name}`);
      }
      for (const name of RETIRED_METHODS) {
        assert.equal(sessionNames.has(name), false, `session catalog still contains retired ${name}`);
      }
      for (const name of NOTIFICATION_METHODS) {
        assert.equal(served.has(name), false, `session catalog unexpectedly exposed ${name}`);
      }
      await checkBellAndEmptyFeed(page, 390, 844);
      await checkBellAndEmptyFeed(page, 1440, 900);
      await t.test('live group human recap creation, edit, whitelist, publish, feed interactions, and unpublish', async () => {
        await runLiveGroupRecapAndFeedFlow(page, gui.origin, fixture);
      });
      const forbiddenCalls = calls.filter(name => FORBIDDEN_CALLS.includes(name));
      assert.deepEqual(forbiddenCalls, [], `unexpected retired/notification requests: ${forbiddenCalls.join(', ')}`);
      for (const expected of [
        'conversations.post', 'conversations.block.edit', 'conversations.members.publish.set',
        'feed.blocks.publish', 'feed.blocks.list', 'feed.blocks.like.set',
        'feed.blocks.save.set', 'feed.blocks.replies.list', 'feed.blocks.ref.resolve',
      ]) {
        assert.ok(calls.includes(expected), `expected live request ${expected} to be dispatched`);
      }
      assert.deepEqual(errors, []);
      t.diagnostic(
        '12 live feed/block methods served; 14 retired names absent; 3 declared-only IPC refusals; 0 retired/notification browser calls',
      );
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

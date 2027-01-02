/** F25.01. Current organization, group admission and the post's own scope are separate facts. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { visibleText } from './daily-checks.mjs';
import { button, feedPage, inBrowser, postCard } from './journey.mjs';
import { admission, history, until } from './paired-session.mjs';
import { cardMenu } from './publication-actions.mjs';
import { item } from './publication.mjs';
import { backToPost, viewPublication } from './publication-entries.mjs';
import { feedButton } from './unread-state.mjs';
import { observeClick } from './reader-evidence.mjs';

const original = target => row => row?.conversationId === target.conversationId && row.blockId === target.blockId;
const nonempty = value => typeof value === 'string' && Boolean(value.trim());
const groupRow = (target, row) => original(target)(row) && row.messageId === target.blockId &&
  row.kind === 'recap' && row.from === target.author && row.author === target.author && row.message === target.message;

function exactPost(target, post, manager) {
  const author = by => by?.kind === 'user' && by.id === target.author && nonempty(by.displayName);
  return nonempty(target.org) && original(target)(post) && post.org === target.org &&
    post.canUnpublish === manager && post.message === target.message &&
    nonempty(post.ref) && post.conversationKind === 'group' && post.conversationTitle === target.title &&
    author(post.author) && author(post.publishedBy) && post.publishedBy.displayName === post.author.displayName;
}

export function memberSource(target, listed, detail, rows, manager = false) {
  return exactPost(target, listed, manager) && exactPost(target, detail, manager) && listed.ref === detail.ref &&
    listed.author.displayName === detail.author.displayName && rows.length === 1 &&
    groupRow(target, rows[0]) && rows[0].published === true && rows[0].publishedBy === target.author;
}

export function readerCard(post, shown) {
  return shown.count === 1 && shown.key === post.conversationId + '/' + post.blockId &&
    shown.publisher === post.author.displayName && shown.title === post.conversationTitle &&
    shown.message === post.message;
}

export function readerStatus(state, hint) {
  const labels = { complete: '', syncing: '正在同步动态…', partial: '部分动态尚未同步', unpaired: '当前仅显示本机动态。' };
  return Object.hasOwn(labels, state) && hint === labels[state];
}

function expects(error, code) {
  try {
    return JSON.parse(error.message)?.code === code;
  } catch {
    return false;
  }
}

async function rowsOf(actor, ref) {
  const rows = await history(actor, ref.conversationId);
  return rows.filter(row => row.messageId === ref.blockId || row.blockId === ref.blockId);
}

async function prepare({ a, b, org }) {
  const { agent } = await a.ipc('agent.create', { name: 'group-helper' });
  const title = '协作测试';
  const { conversationId } = await a.call('conversations.create', {
    members: [agent.agentId], title, idempotencyKey: randomUUID(),
  });
  await a.call('conversations.members.add', {
    conversationId, member: 'org/' + org + '/' + b.from, idempotencyKey: randomUUID(),
  });
  const message = '同群动态' + randomUUID().slice(0, 6);
  const { messageId: blockId } = await a.call('conversations.post', {
    conversationId, message, summary: message, kind: 'recap', idempotencyKey: randomUUID(),
  });
  const ref = { conversationId, blockId };
  const target = { ...ref, message, author: a.from, title, org };
  const rows = await until(async () => {
    try {
      return await rowsOf(b, ref);
    } catch (error) {
      if (expects(error, 'CONVERSATION_NOT_FOUND')) return [];
      throw error;
    }
  }, found => found.length > 0, 50000);
  if (!rows.length) return null;
  const before = await admission(b, org, conversationId);
  assert.ok(before.joinId);
  for (const entries of [rows, await rowsOf(a, ref)]) {
    assert.equal(entries.length, 1);
    assert.ok(groupRow(target, entries[0]));
    assert.equal(entries[0].published, false);
  }
  return { before, ref, target };
}

async function validateReader({ a, b, org }, { before, ref }) {
  const { conversationId } = ref;
  const current = await admission(b, org, conversationId);
  assert.equal(current.joinId, before.joinId);
  assert.equal(current.version, before.version);
  const view = await b.call('conversations.get', { conversationId });
  assert.equal(view.self, b.from);
  assert.equal(view.conversationId, conversationId);
  assert.equal(view.createdBy, a.from);
  assert.equal(view.canManageMembers, false);
  const login = await b.ipc('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && 'user:' + login.owner === b.from);
  assert.deepEqual((await b.ipc('org.list')).orgs.filter(row => row.current).map(row => row.org), [org]);
}

async function excluded({ c, org }, { ref }) {
  const { conversationId } = ref;
  const { items, nextCursor } = await c.call('feed.blocks.list', { list: 'all', limit: 50, org });
  assert.ok(!nextCursor && Array.isArray(items));
  assert.equal(items.filter(original(ref)).length, 0);
  for (const [method, params] of [['conversations.get', { conversationId }], ['feed.blocks.get', { ...ref, org }]]) {
    await assert.rejects(c.call(method, params), error => {
      if (!['CONVERSATION_NOT_FOUND', 'CONVERSATION_NOT_MEMBER', 'BLOCK_NOT_FOUND'].some(code => expects(error, code))) return false;
      const data = JSON.parse(error.message).data;
      return data?.conversationId === conversationId && !data.item && !data.message;
    });
  }
}

async function readPost(actor, ref, org) {
  const rows = await rowsOf(actor, ref);
  const { items, nextCursor } = await actor.call('feed.blocks.list', { list: 'all', limit: 50, org });
  assert.ok(!nextCursor);
  const listed = items.filter(original(ref));
  let detail;
  let missing = false;
  try {
    detail = (await actor.call('feed.blocks.get', { ...ref, org })).item;
  } catch (error) {
    if (!expects(error, 'BLOCK_NOT_FOUND')) throw error;
    missing = true;
  }
  return { rows, listed, detail, missing };
}

function verifyRead(target, { listed, detail, rows }, manager = false) {
  assert.equal(listed.length, 1);
  assert.ok(memberSource(target, listed[0], detail, rows, manager));
  assert.deepEqual(detail.tags, []);
  assert.deepEqual(listed[0].tags, detail.tags);
}

async function selectedCard(page, post) {
  const card = postCard(page, post);
  await card.waitFor();
  const shown = {
    count: await card.count(),
    key: await card.getAttribute('data-block-key'),
    title: await visibleText(card.locator('.feed-card__source-btn, .feed-card__source-text')),
    message: await visibleText(card.locator('.feed-card__summary')),
    publisher: await visibleText(card.locator('.feed-card__publisher')),
  };
  assert.ok(readerCard(post, shown));
}

async function hint(page) {
  const notices = feedPage(page).locator('.feed-notice__text:visible');
  return await notices.count() ? visibleText(notices) : '';
}

export function readerPage(target, post, read, manager = false) {
  if (!read || read.status !== 200 || read.body?.ok !== true || read.body.method !== read.method ||
      read.body.dispatch !== 'dispatched' || read.body.schemaVersion !== 1 ||
      !['feed.blocks.recover', 'feed.blocks.list', 'feed.blocks.get'].includes(read.method)) return false;
  const { result } = read.body;
  const params = read.params;
  if (!params || !nonempty(target.org) || params.org !== target.org ||
      params.tag !== undefined || params.cursor !== undefined ||
      (params.list !== undefined && params.list !== 'all')) return false;
  if ((params.conversationId !== undefined || params.blockId !== undefined || read.method === 'feed.blocks.get') &&
      !original(target)(params)) return false;
  if (read.method === 'feed.blocks.recover' && !['unpaired', 'complete', 'partial'].includes(result?.state)) return false;
  const entries = read.method === 'feed.blocks.get' ? [result?.item] : result?.items;
  if (!Array.isArray(entries)) return false;
  const matching = entries.filter(original(target));
  return matching.length === 1 && matching[0].ref === post.ref && exactPost(target, matching[0], manager) &&
    matching[0].author.displayName === post.author.displayName && isDeepStrictEqual(matching[0].tags, post.tags);
}

function recoveryList(read, org) {
  const body = read?.body;
  const params = read?.params;
  return Boolean(read?.status === 200 && body?.ok === true && body.method === 'feed.blocks.recover' &&
    body.schemaVersion === 1 && body.dispatch === 'dispatched' && params &&
    nonempty(org) && params.org === org && (params.list === undefined || params.list === 'all') &&
    ['tag', 'cursor', 'conversationId', 'blockId'].every(name => params[name] === undefined) &&
    Array.isArray(body.result?.items));
}

function emptyPage(read, org) {
  if (!recoveryList(read, org)) return false;
  const { items, nextCursor, state } = read.body.result;
  return items.length === 0 && !nextCursor && ['complete', 'unpaired', 'partial'].includes(state);
}

export function emptyEvidence(read, shown, org) {
  if (!emptyPage(read, org)) return false;
  const state = read.body.result.state;
  return readerStatus(state, shown.label) && shown.count === 0 &&
    shown.empty === Number(state === 'complete') && shown.retry === Number(state !== 'complete');
}

export function recoverySequence(reads, org, acceptPage) {
  const limit = reads[0]?.params?.limit;
  let ticket;
  for (const read of reads) {
    if (read?.method !== 'feed.blocks.recover' || !recoveryList(read, org)) return false;
    const { params, body: { result } } = read;
    if (params.limit !== limit || params.ticket !== ticket || !nonempty(result.ticket) ||
        (ticket !== undefined && result.ticket !== ticket)) return false;
    if (result.state === 'syncing') {
      ticket = result.ticket;
    } else {
      if (!acceptPage(read)) return false;
      ticket = undefined;
    }
  }
  return reads.length > 0 && ticket === undefined;
}

async function recoveryRead(page, control, org, acceptPage = read => emptyPage(read, org)) {
  await control.waitFor();
  assert.equal(await control.count(), 1);
  const endpoint = new URL('/daemon/request/feed.blocks.recover', page.url()).href;
  let started = false;
  const reads = [];
  const record = request => {
    if (!started || request.frame() !== page.mainFrame() || request.method() !== 'POST' || request.url() !== endpoint) return;
    const params = request.postDataJSON();
    if (params.conversationId || params.blockId || params.tag || params.cursor) return;
    const index = reads.push(null) - 1;
    request.response().then(async response => {
      if (response) reads[index] = { method: 'feed.blocks.recover', status: response.status(), params, body: await response.json() };
    }).catch(() => {});
  };
  page.on('request', record);
  try {
    await observeClick(page, control, () => { started = true; });
    await waitFor(async () => {
      const last = reads.at(-1);
      if (!last || !reads.every(Boolean) || last.body?.result?.state === 'syncing') return false;
      const label = await hint(page);
      if (last !== reads.at(-1)) return false;
      assert.ok(recoverySequence(reads, org, acceptPage), 'reader recovery receipts must match every list refresh');
      return readerStatus(last.body.result.state, label);
    }, 'reader recovery and scope hint');
    return reads.at(-1);
  } finally {
    page.off('request', record);
  }
}

async function emptyList({ page, count }, org) {
  const list = feedPage(page);
  const read = await recoveryRead(page, feedButton(page), org);
  const control = button(list, '重试');
  const empty = list.getByText('暂无动态', { exact: true }).filter({ visible: true });
  const verify = async receipt => {
    if (receipt.body.result.state === 'complete') await empty.waitFor();
    else assert.ok(await control.isVisible() && await control.isEnabled());
    const shown = { label: await hint(page), count: await list.locator('[data-block-key]').count(),
      retry: await control.count(), empty: await empty.count() };
    assert.ok(emptyEvidence(receipt, shown, org));
    assert.equal(count('feed.blocks.publish'), 0);
    console.log('empty member list', receipt.body.result.state, 'retry', Boolean(shown.retry));
  };
  await verify(read);
  if (read.body.result.state !== 'complete') await verify(await recoveryRead(page, control, org));
}

async function chatSource(page, target, post, actor, published = true) {
  const row = item(page, target.blockId);
  const chat = recentConversation(page, target.conversationId);
  const card = row.getByRole('article', { name: 'Recap' });
  await card.waitFor();
  assert.equal(await chat.getAttribute('aria-current'), 'true');
  assert.ok(await chatPage(page).getByRole('heading', { name: target.title, exact: true }).isVisible());
  assert.equal(await visibleText(chat.getByText(target.title, { exact: true })), target.title);
  assert.equal(await visibleText(card.locator('.chat-recap__summary')), target.message);
  if (actor.from !== target.author) {
    assert.equal(await visibleText(row.locator('.chat-message__author')), post.author.displayName);
    assert.equal(await button(card, /^(下架|发布到动态|编辑|请求改稿)$/u).count(), 0);
  }
  const action = button(card, '查看动态');
  assert.equal(await action.count(), Number(published));
  if (published) assert.ok(await action.isVisible());
}

async function inspect(session, scenario, post, route, actor) {
  const { target } = scenario;
  const manager = actor.from === target.author;
  const expected = { ...target, user: target.author, publisher: post.author.displayName, tags: post.tags };
  const reads = await viewPublication(session, expected, route, {
    writes: 0, code: 'F25.01',
    beforeOpen: route === 'card' ? () => chatSource(session.page, target, post, actor) : undefined,
  });
  const page = session.page;
  const usable = reads.filter(read => read.body.result?.state !== 'syncing');
  const matches = usable.filter(read => read.method === 'feed.blocks.get' ||
    read.body.result?.items?.some(original(target)));
  assert.ok(matches.length && matches.every(read => readerPage(target, post, read, manager)));
  const state = usable.filter(read => read.method === 'feed.blocks.recover' && !read.params.blockId).at(-1)?.body.result.state;
  assert.ok(readerStatus(state ?? 'complete', await hint(page)));
  await selectedCard(page, post);
  if (route === 'list' && (state === 'partial' || state === 'unpaired')) {
    await recoveryRead(page, button(feedPage(page), '重试'), target.org, read => readerPage(target, post, read, manager));
    await selectedCard(page, post);
  }
  const result = matches.at(-1).body.result;
  const displayed = result.item ?? result.items.find(original(target));
  const current = await readPost(actor, scenario.ref, target.org);
  verifyRead(target, current, manager);
  assert.equal(current.detail.ref, post.ref);
  assert.equal(displayed.canUnpublish, current.detail.canUnpublish);
  await cardMenu(page, postCard(page, target), target, displayed);
  assert.equal(session.count('feed.blocks.publish') + session.count('conversations.block.edit'), 0);
}

export function withdrawnForReader(target, { rows, listed, detail, missing }) {
  return missing === true && detail === undefined && listed.length === 0 && rows.length === 1 &&
    groupRow(target, rows[0]) && rows[0].published === false;
}

async function waitForListing(actor, { ref, target }, ready) {
  const started = Date.now();
  let read;
  for (const offset of [0, 1500, 4000, 8000, 15000, 30000, 45000, 65000]) {
    const remaining = started + offset - Date.now();
    if (remaining > 0) await delay(remaining);
    read = await readPost(actor, ref, target.org);
    if (ready(read)) break;
  }
  return read;
}

async function afterWithdrawal({ page, count }, lab, scenario, author) {
  const { target, ref } = scenario;
  await backToPost(page, ref);
  const origin = item(page, ref.blockId);
  const link = button(origin, '查看动态');
  await link.waitFor();
  const removed = await lab.a.call('feed.blocks.publish', { ...ref, published: false });
  assert.ok(original(ref)(removed) && removed.published === false);
  for (const actor of [lab.a, lab.b]) {
    const read = await waitForListing(actor, scenario, row => withdrawnForReader(target, row));
    assert.ok(withdrawnForReader(target, read));
  }
  await validateReader(lab, scenario);
  if (await link.isVisible() && await link.isEnabled()) {
    await link.click();
    await page.getByText('原动态已不存在或你无权查看。', { exact: true }).first().waitFor();
    assert.equal(await postCard(page, ref).count(), 0);
    assert.ok(!(await feedPage(page).innerText()).includes(target.message));
    await backToPost(page, ref);
  }
  assert.equal(await visibleText(origin.locator('.chat-recap__summary')), target.message);
  assert.equal(await link.count(), 0);
  await emptyList({ page, count }, lab.org);
  await backToPost(page, ref);
  await chatSource(page, target, author, lab.b, false);
  assert.equal(count('feed.blocks.publish') + count('conversations.block.edit'), 0);
  await validateReader(lab, scenario);
}

export async function memberFeed(lab, { check, block }) {
  const { a, b, org, browser } = lab;
  let scenario;
  if (!await check('action', async () => { scenario = await prepare(lab); }) || !scenario) {
    if (!scenario) block('action', 'Group admission and source message required');
    block('outcome', 'Second account cannot verify original group message');
    block('recovery', 'Original source unavailable');
    return;
  }
  const { target, ref } = scenario;
  await check('action', () => inBrowser({ ...b, browser, visit: session => emptyList(session, org) }));
  let author;
  if (!await check('action', async () => {
    const result = await a.call('feed.blocks.publish', { ...ref, published: true });
    assert.ok(original(ref)(result) && result.published === true && result.publishedBy?.id === a.from);
    const own = await readPost(a, ref, org);
    author = own.detail;
    verifyRead(target, own, true);
    await validateReader(lab, scenario);
    console.log('reader admission and writer publication confirmed', { scoped: target.org !== null });
  })) {
    block('outcome', 'Author post not confirmed');
    block('recovery', 'Author post not confirmed');
    return;
  }
  await check('outcome', () => excluded(lab, scenario));
  await check('outcome', () => inBrowser({ ...a, browser,
    visit: session => inspect(session, scenario, author, 'card', a) }));
  await check('outcome', async () => {
    const read = await waitForListing(b, scenario, row => row.rows[0]?.published && row.listed.length && row.detail);
    await validateReader(lab, scenario);
    console.log('member feed readback', { original: read.rows.length === 1, published: read.rows[0]?.published,
      listed: read.listed.length, detail: Boolean(read.detail) });
    verifyRead(target, read);
    assert.equal(read.detail.ref, author.ref);
  });
  await check('outcome', () => inBrowser({ ...b, browser, visit: async session => {
    for (const [route, phase] of [['list', 'outcome'], ['card', 'recovery']]) {
      await check(phase, async () => {
        await validateReader(lab, scenario);
        await inspect(session, scenario, author, route, b);
        await validateReader(lab, scenario);
        if (route === 'card') await afterWithdrawal(session, lab, scenario, author);
      });
    }
  } }));
}
